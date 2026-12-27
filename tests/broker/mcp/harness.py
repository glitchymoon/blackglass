"""The connector inside the broker app, on a loopback port, with a fake vault per session."""

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, Literal
from uuid import UUID

import httpx2
import pytest
import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, Request
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from tests.fakes import samples
from tests.fakes.vault import FakeVault, utc_now

from broker.app import create_base_app
from broker.interfaces import (
    DocumentSource,
    EmployeeLogin,
    Session,
    SourceDocument,
    TicketSigner,
    VaultAccess,
    VaultManager,
)
from broker.mcp import HttpVaultClient, InMemorySessionStore, McpConnector, McpSettings

PUBLIC_URL = "https://broker.test"
ONE = "made-up-mcp-token-one"
TWO = "made-up-mcp-token-two"
FILE_NAME = "Acme Corp - Project Falcon agreement.txt"

Mode = Literal["legacy", "auto"]
MODES: tuple[Mode, ...] = ("legacy", "auto")
"""`legacy` is the 2025 protocol, with a handshake and MCP sessions. `auto` is 2026-07-28."""


class Login:
    def __init__(self) -> None:
        self.employees = {ONE: "employee-1", TWO: "employee-2"}

    async def require(self, request: Request) -> str:
        raise NotImplementedError

    def employee_for_mcp_token(self, token: str) -> str | None:
        return self.employees.get(token)


class Source:
    def __init__(self) -> None:
        self.document: SourceDocument | None = SourceDocument(
            name=FILE_NAME, content=samples.read("contract.txt").encode()
        )
        self.error: Exception | None = None
        self.fetched: list[tuple[str, str]] = []

    async def fetch(self, employee_id: str, description: str) -> SourceDocument | None:
        self.fetched.append((employee_id, description))
        if self.error:
            raise self.error
        return self.document


class Signer:
    def __init__(self) -> None:
        key = Ed25519PrivateKey.generate().public_key()
        self.pem = key.public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        ).decode()
        self.error: Exception | None = None

    @property
    def public_key_pem(self) -> str:
        if self.error:
            raise self.error
        return self.pem

    def sign(self, session: Session) -> str:
        raise AssertionError("the connector must never make a ticket")


class VaultNetwork(httpx2.AsyncBaseTransport):
    """Routes each vault's host name to its fake. Set `fault` to make calls misbehave."""

    def __init__(self) -> None:
        self.hosts: dict[str, httpx2.ASGITransport] = {}
        self.paths: list[str] = []
        self.fault: Callable[[httpx2.Request], Awaitable[httpx2.Response | None]] | None = None

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.paths.append(request.url.path)
        if self.fault and (response := await self.fault(request)) is not None:
            return response
        if request.url.host not in self.hosts:
            raise httpx2.ConnectError(f"no vault at {request.url}")
        return await self.hosts[request.url.host].handle_async_request(request)


class Manager:
    """Makes fake vaults, and remembers which are still running."""

    def __init__(self, network: VaultNetwork) -> None:
        self.network = network
        self.clock = utc_now
        self.live: dict[UUID, FakeVault] = {}
        self.accesses: list[VaultAccess] = []
        self.destroyed: list[UUID] = []
        self.create_error: Exception | None = None
        self.destroy_error: Exception | None = None
        self.before_ready: Callable[[], Awaitable[None]] | None = None

    async def create(self, session_id: UUID) -> VaultAccess:
        number = len(self.accesses) + 1
        access = VaultAccess(f"https://vault-{number}.test", f"made-up-vault-token-{number}")
        self.accesses.append(access)
        vault = FakeVault(access.token, lambda: self.clock())
        self.live[session_id] = vault
        self.network.hosts[f"vault-{number}.test"] = httpx2.ASGITransport(app=vault.app)
        if self.before_ready:
            await self.before_ready()
        # After the vault exists, so that only `destroy` gets rid of it.
        if self.create_error:
            raise self.create_error
        return access

    async def destroy(self, session_id: UUID) -> None:
        # A real vault takes a while to destroy, which a cancelled call must sit through.
        await asyncio.sleep(0.01)
        if self.destroy_error:
            raise self.destroy_error
        self.destroyed.append(session_id)
        self.live.pop(session_id, None)


class Harness:
    def __init__(
        self,
        store: InMemorySessionStore | None = None,
        *,
        source: DocumentSource | None = None,
        manager: VaultManager | None = None,
        login: EmployeeLogin | None = None,
        signer: TicketSigner | None = None,
        **settings: Any,
    ) -> None:
        """A part given here takes the place of its stand-in, in the connector only."""
        self.login = Login()
        self.source = Source()
        self.signer = Signer()
        self.network = VaultNetwork()
        self.manager = Manager(self.network)
        self.store = store or InMemorySessionStore()
        self.settings = McpSettings(
            public_url=PUBLIC_URL,
            company_terms_file=samples.DEMO / "company_terms.json",
            **settings,
        )
        self.connector = McpConnector(
            self.settings,
            source=source or self.source,
            manager=manager or self.manager,
            store=self.store,
            vaults=HttpVaultClient(self.network),
            signer=signer or self.signer,
            login=login or self.login,
        )
        self.url = ""

    def vault(self, session_id: str) -> FakeVault:
        return self.manager.live[UUID(session_id)]

    async def nothing_left(self) -> bool:
        return not self.manager.live and not await self.store.list_all()

    def app(self) -> FastAPI:
        """The broker app with only the connector in it."""
        app = create_base_app()
        app.router.routes.append(self.connector.route)
        inner = app.router.lifespan_context

        @asynccontextmanager
        async def lifespan(app: FastAPI) -> AsyncGenerator[Any]:
            async with self.connector.lifespan(), inner(app) as state:
                yield state

        app.router.lifespan_context = lifespan
        return app

    @asynccontextmanager
    async def serving(self) -> AsyncGenerator["Harness"]:
        # So that a call that never returns fails its test instead of hanging the run.
        async with asyncio.timeout(30), serve(self.app()) as base:
            self.url = f"{base}/mcp"
            yield self

    @asynccontextmanager
    async def ai(self, token: str = ONE, mode: Mode = "auto") -> AsyncGenerator[Client]:
        """An AI tool, using the MCP package's own client."""
        headers = {"Authorization": f"Bearer {token}"}
        async with (
            httpx2.AsyncClient(headers=headers, timeout=60, trust_env=False) as http,
            Client(streamable_http_client(self.url, http_client=http), mode=mode) as client,
        ):
            yield client


@asynccontextmanager
async def serve(app: FastAPI) -> AsyncGenerator[str]:
    config = uvicorn.Config(
        app,
        port=0,
        ws="none",
        lifespan="on",
        log_config=None,
        log_level=logging.NOTSET,
        timeout_graceful_shutdown=1,
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    await eventually(lambda: server.started)
    try:
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


async def eventually(condition: Callable[[], object], seconds: float = 5) -> None:
    async with asyncio.timeout(seconds):
        while True:
            if condition():
                return
            await asyncio.sleep(0.01)


async def call(client: Client, tool: str, **arguments: str) -> dict[str, Any]:
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


async def refusal(client: Client, tool: str, **arguments: str) -> str:
    result = await client.call_tool(tool, arguments)
    assert result.is_error, result.structured_content
    text = json.loads(result.model_dump_json())["content"][0]["text"]
    return text.removeprefix(f"Error executing tool {tool}: ")


async def request(client: Client) -> str:
    link = await call(
        client, "request_document", description="the client contract", task="Summarize the risks."
    )
    return link["session_id"]


# Raw requests, for what the package's client cannot be made to do.


def post(
    harness: Harness,
    http: httpx2.AsyncClient,
    message: dict[str, Any],
    token: str | None = ONE,
    **headers: str,
) -> Awaitable[httpx2.Response]:
    all_headers = {"Accept": "application/json, text/event-stream", **headers}
    if token is not None:
        all_headers["Authorization"] = f"Bearer {token}"
    return http.post(harness.url, json=message, headers=all_headers)


INITIALIZE: dict[str, Any] = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


def tool_call(tool: str, **arguments: str) -> dict[str, Any]:
    params = {"name": tool, "arguments": arguments}
    return {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": params}


async def handshake(harness: Harness, http: httpx2.AsyncClient, token: str = ONE) -> dict[str, str]:
    """Open a 2025 MCP session and return the headers that use it."""
    response = await post(harness, http, INITIALIZE, token)
    assert response.status_code == 200
    headers = {
        "Mcp-Session-Id": response.headers["mcp-session-id"],
        "MCP-Protocol-Version": "2025-11-25",
    }
    ready = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert (await post(harness, http, ready, token, **headers)).status_code == 202
    return headers


async def abandon(reached: asyncio.Event, work: Awaitable[object]) -> None:
    """Cancel `work` once it has got as far as `reached`, as an AI tool does when stopped."""
    task = asyncio.ensure_future(work)
    async with asyncio.timeout(5):
        await reached.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def hang_up(broker: Harness, message: dict[str, object]) -> None:
    """Send a 2025 call and drop the connection without cancelling it."""
    async with httpx2.AsyncClient(trust_env=False, timeout=10) as http:
        headers = await handshake(broker, http)
        with pytest.raises(httpx2.ReadTimeout):
            await http.post(
                broker.url,
                json=message,
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {ONE}",
                    **headers,
                },
                timeout=1,
            )
