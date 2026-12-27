import asyncio
import json
import logging
import re
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Final, cast

import httpx2

from broker.tls import tls_context
from broker.vaults.settings import VaultSettings

PREFIX: Final = "bg-v-s-"
VAULT_NAME: Final = re.compile(r"bg-v-s-[0-9a-f]{16}")
REQUEST_TIMEOUT: Final = 10.0
# Forking and starting answer only when they are done.
_SLOW_REQUEST_TIMEOUT: Final = 45.0
_ROOT: Final = "/v1/sprites"
_DENY_ALL: Final = [{"domain": "*", "action": "deny"}]
_PUBLIC_URL: Final = re.compile(r"https://([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)\.sprites\.app/?")

type JsonObject = dict[str, object]

_silent: ContextVar[bool] = ContextVar("vault_http_silent", default=False)


def _outside_vault_request(_record: logging.LogRecord) -> bool:
    return not _silent.get()


# httpx2 logs URLs, and the transport's debug traces can include sensitive headers and errors.
for _name in (
    "httpx2",
    "httpcore2.connection",
    "httpcore2.http11",
    "httpcore2.http2",
    "httpcore2.proxy",
    "httpcore2.socks",
):
    logging.getLogger(_name).addFilter(_outside_vault_request)


@contextmanager
def quiet_http() -> Generator[None]:
    token = _silent.set(True)
    try:
        yield
    finally:
        _silent.reset(token)


class VaultLifecycleError(Exception):
    """A lifecycle operation failed. Messages may be logged without disclosing API data."""


def _object(value: object) -> JsonObject:
    if not isinstance(value, dict):
        raise ValueError
    return cast(JsonObject, value)


def _unique_object(pairs: list[tuple[str, object]]) -> JsonObject:
    result: JsonObject = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _decode(content: bytes) -> JsonObject:
    body = _object(json.loads(content, object_pairs_hook=_unique_object))
    if body.get("type") == "error" or "error" in body:
        raise ValueError
    return body


def _vault_path(name: str) -> str:
    if not VAULT_NAME.fullmatch(name):
        raise VaultLifecycleError("Invalid vault name.")
    return f"{_ROOT}/{name}"


def _created_at(value: object) -> float | None:
    if isinstance(value, str):
        try:
            date = datetime.fromisoformat(value)
            if date.tzinfo is not None:
                return date.timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return None


def _origin(value: object, name: str) -> str:
    if isinstance(value, str) and (match := _PUBLIC_URL.fullmatch(value)):
        label = match[1]
        short_suffix = label.removeprefix(f"{name}-")
        if (label.startswith(f"{name}-") and short_suffix.isalnum()) or label.startswith(
            f"http--{name}--default--"
        ):
            return value.removesuffix("/")
    raise VaultLifecycleError("Sprites returned an unexpected vault address.")


class Sprites:
    def __init__(
        self, settings: VaultSettings, transport: httpx2.AsyncBaseTransport | None
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._tls = tls_context()

    async def fork(self, name: str) -> None:
        _vault_path(name)
        await self._event(
            "POST",
            f"{_ROOT}/bg-v-template/fork",
            {"id": "v1", "new_sprite_name": name},
            frozenset({"fork"}),
        )

    async def verify_seal(self, name: str) -> None:
        body = await self._json(f"{_vault_path(name)}/policy/network")
        if body.get("rules") != _DENY_ALL:
            raise VaultLifecycleError("The vault did not inherit the deny-all policy.")

    async def install_service(self, name: str, token: str) -> None:
        await self._event(
            "PUT",
            f"{_vault_path(name)}/services/http",
            {
                "endpoint": {"port": 8080, "protocol": "http"},
                "process": {
                    "argv": self._settings.service_argv,
                    "env": {"VAULT_BROKER_TOKEN": token},
                },
                "restart": "always",
            },
            frozenset({"sprite"}),
        )

    async def start(self, name: str) -> None:
        await self._event(
            "POST", f"{_vault_path(name)}/start", {}, frozenset({"vm", "sprite_resumed"})
        )

    async def ready_origin(self, name: str) -> str | None:
        body = await self._json(f"{_vault_path(name)}/services/http")
        data = body.get("data")
        if isinstance(data, dict):
            service = cast(JsonObject, data)
            runtime = service.get("runtime")
            if isinstance(runtime, dict) and cast(JsonObject, runtime).get("ready") is True:
                return _origin(service.get("public_url"), name)
        return None

    async def exists(self, name: str) -> bool:
        response = await self._request("GET", _vault_path(name), allowed=(200, 404))
        if response.status_code == 404:
            return False
        self._json_body(response)
        return True

    async def delete(self, name: str) -> bool:
        path = _vault_path(name)
        response = await self._request("DELETE", path, allowed=(204, 404))
        # A delete can continue in the background after the API accepts it.
        return response.status_code == 404 or not await self.exists(name)

    async def inventory(self) -> dict[str, float | None]:
        result: dict[str, float | None] = {}
        params = {"prefix": PREFIX, "max_results": "500"}
        seen: set[str] = set()
        while True:
            page = await self._json(_ROOT, params)
            entries = page.get("sprites")
            if not isinstance(entries, list):
                raise VaultLifecycleError("Sprites returned an unreadable inventory.")
            for entry in cast(list[object], entries):
                record = cast(JsonObject, entry) if isinstance(entry, dict) else {}
                name = record.get("name")
                if not isinstance(name, str):
                    # Skipping it could overlook a vault that is still running.
                    raise VaultLifecycleError("Sprites returned an unreadable inventory.")
                if VAULT_NAME.fullmatch(name):
                    result[name] = _created_at(record.get("created_at"))
            cursor = page.get("next_continuation_token")
            if cursor is None and page.get("has_more") is not True:
                return result
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise VaultLifecycleError("Sprites returned an invalid inventory page.")
            seen.add(cursor)
            params["continuation_token"] = cursor

    async def _event(
        self, method: str, path: str, body: JsonObject, terminal: frozenset[str]
    ) -> None:
        response = await self._request(method, path, body=body, seconds=_SLOW_REQUEST_TIMEOUT)
        try:
            events = [_decode(line) for line in response.content.splitlines() if line.strip()]
            if events and any(events[-1].get("type") == event for event in terminal):
                return
        except ValueError:
            pass
        raise VaultLifecycleError("Sprites did not confirm the operation.")

    async def _json(self, path: str, params: dict[str, str] | None = None) -> JsonObject:
        return self._json_body(await self._request("GET", path, params=params))

    @staticmethod
    def _json_body(response: httpx2.Response) -> JsonObject:
        try:
            return _decode(response.content)
        except ValueError:
            pass
        raise VaultLifecycleError("Sprites returned an unreadable answer.")

    async def _request(
        self,
        method: str,
        path: str,
        *,
        body: JsonObject | None = None,
        params: dict[str, str] | None = None,
        allowed: tuple[int, ...] = (200,),
        seconds: float = REQUEST_TIMEOUT,
    ) -> httpx2.Response:
        authorization = f"Bearer {self._settings.fly_token.get_secret_value()}"
        response = None
        try:
            with quiet_http():
                async with (
                    asyncio.timeout(seconds),
                    httpx2.AsyncClient(
                        base_url="https://api.sprites.dev",
                        transport=self._transport,
                        follow_redirects=False,
                        trust_env=False,
                        verify=self._tls,
                        timeout=seconds,
                        headers={
                            "Authorization": authorization,
                            "Sprites-Api-Version": "2026-12-01",
                        },
                    ) as client,
                ):
                    response = await client.request(method, path, json=body, params=params)
        except Exception:
            # Transport exceptions can carry raw request or response data.
            response = None
        if response is not None:
            if response.status_code in allowed:
                return response
            raise VaultLifecycleError(f"Sprites returned HTTP {response.status_code}.")
        raise VaultLifecycleError("Sprites did not answer.")
