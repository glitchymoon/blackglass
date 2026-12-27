"""The broker as it is deployed, with only Box, Fly.io and the vaults replaced."""

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import httpx2
import jwt
import pytest
from fastapi.testclient import TestClient
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError
from tests.broker.login.standins import ALICE, BOB, PASSWORDS, TOKENS, employees, ticket_in
from tests.broker.mcp.harness import Source, VaultNetwork, call, eventually, serve
from tests.broker.mcp.test_real_parts import Stall
from tests.broker.vaults.support import Clock, FakeSprites
from tests.fakes import samples
from tests.fakes.vault import FakeVault

from broker.app import Services, create_app
from broker.mcp import HttpVaultClient
from broker.receipts import SqliteReceiptStore
from broker.vaults.sprites import VaultLifecycleError
from contracts import TICKET_ALGORITHM


class LiveClock(Clock):
    async def sleep(self, seconds: float, /) -> None:
        self.advance(seconds)
        # The watcher runs for the whole test, so let the rest have a turn.
        await asyncio.sleep(0.01)


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    receipts = tmp_path / "receipts.sqlite"
    listed = json.dumps([employee.model_dump() for employee in employees()])
    for name, value in {
        "BROKER_LOGIN_EMPLOYEES": listed,
        "BROKER_RECEIPTS_PATH": str(receipts),
        "BROKER_MCP_PUBLIC_URL": "https://broker.test",
        "BROKER_MCP_COMPANY_TERMS_FILE": str(samples.DEMO / "company_terms.json"),
    }.items():
        monkeypatch.setenv(name, value)
    return receipts


class World:
    def __init__(self) -> None:
        self.fly = FakeSprites(LiveClock())
        self.source = Source()
        self.network = VaultNetwork()
        self.vaults: list[FakeVault] = []
        self.network.fault = self._serve_any_sprite
        self.app = create_app(
            Services(self.source, self.fly.manager(), HttpVaultClient(self.network))
        )

    async def _serve_any_sprite(self, sent: httpx2.Request) -> None:
        if sent.url.host not in self.network.hosts:
            token = sent.headers["authorization"].removeprefix("Bearer ")
            self.vaults.append(FakeVault(token))
            self.network.hosts[sent.url.host] = httpx2.ASGITransport(app=self.vaults[-1].app)


@asynccontextmanager
async def ai(base: str, employee_id: str) -> AsyncGenerator[Client]:
    headers = {"Authorization": f"Bearer {TOKENS[employee_id]}"}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=30, trust_env=False) as http,
        Client(streamable_http_client(f"{base}/mcp", http_client=http)) as client,
    ):
        yield client


@asynccontextmanager
async def browser(base: str, employee_id: str) -> AsyncGenerator[httpx2.AsyncClient]:
    async with httpx2.AsyncClient(
        base_url=base, headers={"Sec-Fetch-Site": "same-origin"}, trust_env=False
    ) as client:
        form = {"employee_id": employee_id, "password": PASSWORDS[employee_id]}
        response = await client.post("/login", data=form)
        assert response.status_code == 303
        # By hand, because the client keeps `Secure` cookies from a plain HTTP address.
        cookies = [value.split(";")[0] for value in response.headers.get_list("set-cookie")]
        client.headers["Cookie"] = "; ".join(cookies)
        yield client


def test_a_request_goes_from_the_ai_tool_to_the_receipt(settings: Path) -> None:
    async def run() -> None:
        world = World()
        async with asyncio.timeout(30), serve(world.app) as base, ai(base, ALICE) as tool:
            link = await call(
                tool, "request_document", description="the client contract", task="Summarize."
            )
            session_id = link["session_id"]
            assert link["approval_url"] == f"https://broker.test/sessions/{session_id}"
            [vault] = world.vaults

            async with browser(base, ALICE) as alice, browser(base, BOB) as bob:
                page = await alice.get(f"/sessions/{session_id}")
                assert page.status_code == 200
                # The key the vault got with the document fits the ticket the browser gets.
                assert vault.ingested
                claims = jwt.decode(
                    ticket_in(page.text),
                    vault.ingested.ticket_public_key,
                    algorithms=[TICKET_ALGORITHM],
                )
                assert claims["session_id"] == session_id
                assert (await bob.get(f"/sessions/{session_id}")).status_code == 404

                vault.approve(samples.read("approved.txt"))
                context = await call(tool, "get_approved_context", session_id=session_id)
                assert context == {"status": "approved", "text": samples.read("approved.txt")}
                await call(tool, "submit_answer", session_id=session_id, answer="Done.")
                vault.finish()

                # Nobody asks for this: the watcher keeps the receipt, then removes the vault.
                await eventually(lambda: not world.fly.records, seconds=10)
                assert (await alice.get(f"/receipts/{session_id}")).status_code == 200
                assert (await bob.get(f"/receipts/{session_id}")).status_code == 404

    asyncio.run(run())
    assert settings.exists()


def test_stopping_the_broker_removes_the_vaults(settings: Path) -> None:
    async def run() -> FakeSprites:
        world = World()
        async with asyncio.timeout(30), serve(world.app) as base, ai(base, ALICE) as tool:
            await call(tool, "request_document", description="contract", task="Summarize.")
            assert world.fly.records
        return world.fly

    assert not asyncio.run(run()).records


@pytest.mark.usefixtures("settings")
@pytest.mark.parametrize("step", ["fork", "install", "ready"])
def test_stopping_the_broker_while_a_vault_is_made_leaves_nothing(step: str) -> None:
    async def run() -> FakeSprites:
        world = World()
        stall = Stall(world.fly, step)

        async def ask(base: str) -> None:
            async with ai(base, ALICE) as tool:
                await call(tool, "request_document", description="contract", task="Do.")

        async with asyncio.timeout(30):
            async with serve(world.app) as base:
                asking = asyncio.create_task(ask(base))
                await stall.reached.wait()
            # The broker has stopped. How that looked to the AI tool does not matter here.
            await asyncio.wait([asking])
            asking.exception()
        return world.fly

    assert not asyncio.run(run()).records


@pytest.mark.usefixtures("settings")
def test_only_a_known_token_reaches_the_tools() -> None:
    async def run() -> None:
        world = World()
        async with serve(world.app) as base, httpx2.AsyncClient(trust_env=False) as http:
            for headers in ({}, {"Authorization": "Bearer unknown"}):
                refused = await http.post(f"{base}/mcp", json={}, headers=headers)
                assert refused.status_code == 401
            assert (await http.get(f"{base}/health")).status_code == 200

    asyncio.run(run())


@pytest.mark.usefixtures("settings")
@pytest.mark.parametrize("missing", ["BROKER_LOGIN_EMPLOYEES", "BROKER_RECEIPTS_PATH"])
def test_a_missing_setting_stops_startup(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    monkeypatch.delenv(missing)

    with pytest.raises(ValidationError):
        World()


def test_a_bad_port_stops_startup_before_the_receipts_are_opened(
    settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World()
    monkeypatch.setenv("BROKER_PORT", "fake-secret")

    with pytest.raises(ValidationError) as error, TestClient(world.app):
        pass

    assert "fake-secret" not in str(error.value)
    assert not settings.exists()


@pytest.mark.usefixtures("settings")
def test_the_receipts_are_closed_when_fly_is_down_at_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[SqliteReceiptStore] = []
    open_file = SqliteReceiptStore.open

    def spy(store: SqliteReceiptStore) -> SqliteReceiptStore:
        opened.append(store)
        return open_file(store)

    monkeypatch.setattr(SqliteReceiptStore, "open", spy)
    world = World()
    world.fly.list_down = True

    with pytest.raises(VaultLifecycleError), TestClient(world.app):
        pass

    [store] = opened
    with pytest.raises(RuntimeError, match="not open"):
        asyncio.run(store.get(uuid4()))

    # The same app can be started again once Fly is back.
    world.fly.list_down = False
    with TestClient(world.app) as client:
        assert client.get("/health").is_success
        assert client.portal is not None
        assert client.portal.call(store.get, uuid4()) is None


@pytest.mark.usefixtures("settings")
def test_the_real_services_need_their_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValidationError):
        create_app()

    monkeypatch.setenv("BROKER_BOX_API_URL", "http://sprite.internal/box/2.0")
    monkeypatch.setenv("BROKER_BOX_FOLDER_ID", "123")
    monkeypatch.setenv("BROKER_VAULTS_FLY_TOKEN", "made-up")
    monkeypatch.setenv("BROKER_VAULTS_SERVICE_ARGV", '["/app/serve-vault"]')

    paths = create_app().openapi()["paths"]

    assert {"/health", "/login", "/sessions/{session_id}"} <= paths.keys()
