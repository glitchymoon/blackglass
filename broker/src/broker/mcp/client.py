"""The broker's calls to a vault."""

import asyncio
import logging
from contextlib import nullcontext
from contextvars import ContextVar
from http import HTTPStatus
from typing import Final
from weakref import WeakValueDictionary

import anyio
import httpx2

from broker.interfaces import VaultAccess, VaultConflictError, VaultUnavailableError
from broker.tls import tls_context
from contracts import (
    MAX_DOCUMENT_BYTES,
    AnswerRequest,
    IngestRequest,
    Receipt,
    ReleaseResponse,
)

# The largest answer is the approved text, which JSON escaping can make six times longer.
MAX_RESPONSE_BYTES: Final = 8 * MAX_DOCUMENT_BYTES
MAX_RECEIPT_BYTES: Final = 64 * 1024
# At once, to one vault. Each can hold an answer of that size in memory.
MAX_CALLS_PER_VAULT: Final = 2
_REQUEST_TIMEOUT: Final = 10.0
# Bounds an answer that trickles in.
_CALL_DEADLINE: Final = 30.0

# The HTTP client logs request URLs, and its transport logs headers. Those are the vault's
# address and token, so both stay silent during a call to a vault.
_calling: ContextVar[bool] = ContextVar("vault_calling", default=False)


def _outside_a_vault_call(_record: logging.LogRecord) -> bool:
    return not _calling.get()


for _name in ("httpx2", "httpcore2.connection", "httpcore2.http11"):
    logging.getLogger(_name).addFilter(_outside_a_vault_call)


class HttpVaultClient:
    """The `VaultClient` that talks to a vault over HTTP."""

    def __init__(self, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._transport = transport
        self._tls = tls_context()
        self._places: WeakValueDictionary[str, asyncio.Semaphore] = WeakValueDictionary()

    async def ingest(self, vault: VaultAccess, request: IngestRequest) -> None:
        body = request.model_dump_json().encode()
        await self._call(vault, "POST", "/ingest", HTTPStatus.ACCEPTED, body)

    async def release(self, vault: VaultAccess) -> ReleaseResponse:
        content = await self._call(vault, "GET", "/release", HTTPStatus.OK)
        try:
            return ReleaseResponse.model_validate_json(content)
        except ValueError:
            pass
        # Raised out here, so that the caught error, which holds the answer, is not attached.
        raise VaultUnavailableError("The vault gave an unexpected answer.")

    async def submit_answer(self, vault: VaultAccess, request: AnswerRequest) -> None:
        body = request.model_dump_json().encode()
        await self._call(vault, "POST", "/answer", HTTPStatus.NO_CONTENT, body)

    async def receipt(self, vault: VaultAccess) -> Receipt:
        content = await self._call(vault, "GET", "/receipt", HTTPStatus.OK)
        try:
            return Receipt.model_validate_json(content)
        except ValueError:
            pass
        raise VaultUnavailableError("The vault gave an unexpected answer.")

    async def _call(
        self,
        vault: VaultAccess,
        method: str,
        path: str,
        expected: HTTPStatus,
        body: bytes | None = None,
    ) -> bytes:
        silenced = _calling.set(True)
        try:
            status, content = await self._send(vault, method, path, body)
        except Exception:
            status, content = None, b""
        finally:
            _calling.reset(silenced)
        # Raised out here, because an error raised above would keep the caught one attached, and
        # that one can carry the address, the token or parts of the body.
        if status == HTTPStatus.CONFLICT:
            raise VaultConflictError("The call does not fit the session's status.")
        if status != expected:
            raise VaultUnavailableError("The vault could not be used.")
        return content

    async def _send(
        self, vault: VaultAccess, method: str, path: str, body: bytes | None
    ) -> tuple[int, bytes]:
        # Uncompressed, so the size limit counts the bytes that actually arrive.
        headers = {"Authorization": f"Bearer {vault.token}", "Accept-Encoding": "identity"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        # A receipt is small and must not wait: the vault is deleted soon after it is asked for.
        is_receipt = path == "/receipt"
        limit = MAX_RECEIPT_BYTES if is_receipt else MAX_RESPONSE_BYTES
        places = (
            nullcontext()
            if is_receipt
            else self._places.setdefault(vault.base_url, asyncio.Semaphore(MAX_CALLS_PER_VAULT))
        )
        with anyio.fail_after(_CALL_DEADLINE):
            # trust_env off: a proxy variable must not see the document or the token.
            async with (
                places,
                httpx2.AsyncClient(
                    transport=self._transport,
                    timeout=_REQUEST_TIMEOUT,
                    trust_env=False,
                    follow_redirects=False,
                    verify=self._tls,
                ) as client,
                client.stream(
                    method, f"{vault.base_url}{path}", headers=headers, content=body
                ) as response,
            ):
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise VaultUnavailableError("The vault sent a compressed answer.")
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content += chunk
                    if len(content) > limit:
                        raise VaultUnavailableError("The vault's answer is too large.")
                return response.status_code, bytes(content)
