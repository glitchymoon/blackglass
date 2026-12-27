"""The connector with the broker's real Box source, vault manager, login and ticket signer."""

import asyncio
import logging

import httpx2
import pytest
from tests.broker.mcp.harness import (
    MODES,
    ONE,
    Harness,
    Mode,
    abandon,
    call,
    eventually,
    hang_up,
    refusal,
    request,
    tool_call,
)
from tests.broker.vaults.support import BODY, FakeSprites
from tests.broker.vaults.support import Clock as SpriteClock
from tests.fakes.vault import FakeVault

from broker.box import BoxSettings, BoxSource
from broker.login import Ed25519TicketSigner, PasswordLogin
from broker.login.employees import Employee
from broker.login.hashing import hash_token, random_password_hash
from broker.mcp import service
from broker.vaults import SpriteVaultManager
from contracts import SessionStatus

STEPS = ["fork", "install", "ready"]


def serve_any_sprite(broker: Harness) -> None:
    """Put a fake vault behind each Sprite address, with the token the manager made for it."""

    async def route(sent: httpx2.Request) -> None:
        if sent.url.host not in broker.network.hosts:
            token = sent.headers["authorization"].removeprefix("Bearer ")
            vault = FakeVault(token)
            broker.network.hosts[sent.url.host] = httpx2.ASGITransport(app=vault.app)

    broker.network.fault = route


async def started(fly: FakeSprites) -> SpriteVaultManager:
    manager = fly.manager()
    await manager.startup()
    return manager


class Stall:
    """Hangs one Sprites call once, as a slow Fly.io API would."""

    def __init__(self, fly: FakeSprites, step: str) -> None:
        self.reached = asyncio.Event()

        async def hang(operation: str, _: httpx2.Request, response: httpx2.Response):
            if operation == step and not self.reached.is_set():
                self.reached.set()
                await asyncio.sleep(60)
            return response

        fly.hook = hang


def test_opens_a_session_with_the_real_parts() -> None:
    async def run() -> None:
        login = PasswordLogin(
            [
                Employee(
                    id="employee-1",
                    password_hash=random_password_hash(),
                    mcp_token_hash=hash_token(ONE),
                )
            ]
        )
        signer = Ed25519TicketSigner()
        fly = FakeSprites(SpriteClock())
        broker = Harness(manager=await started(fly), login=login, signer=signer)
        serve_any_sprite(broker)
        async with broker.serving(), broker.ai() as ai:
            session_id = await request(ai)

            waiting = await refusal(ai, "submit_answer", session_id=session_id, answer="x")
            [session] = await broker.store.list_all()

        assert waiting == service.NOT_TAKEN[SessionStatus.IN_REVIEW]
        assert session.employee_id == "employee-1"
        assert len(fly.records) == 1
        assert broker.network.paths == ["/ingest", "/answer", "/release"]

    asyncio.run(run())


@pytest.mark.parametrize("failing", [*STEPS, "start", "rules"])
def test_a_sprites_failure_is_a_fixed_phrase_and_leaves_nothing(
    failing: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def run() -> None:
        fly = FakeSprites(SpriteClock())
        broker = Harness(manager=await started(fly))

        async def fail(operation: str, _: httpx2.Request, response: httpx2.Response):
            return httpx2.Response(500, content=BODY) if operation == failing else response

        fly.hook = fail
        async with broker.serving(), broker.ai() as ai:
            said = await refusal(ai, "request_document", description="contract", task="Check.")

            assert said == service.NOT_OPENED
            assert not fly.records
            assert not await broker.store.list_all()

    with caplog.at_level(logging.INFO):
        asyncio.run(run())
    assert BODY not in caplog.text


def test_a_box_failure_is_a_fixed_phrase_and_leaves_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def run() -> None:
        box = BoxSource(
            BoxSettings(api_url="https://box.test/2.0", folder_id="1"),
            httpx2.MockTransport(lambda _: httpx2.Response(500, text="made-up-box-detail")),
        )
        broker = Harness(source=box)
        async with broker.serving(), broker.ai() as ai:
            said = await refusal(ai, "request_document", description="contract", task="Check.")

            assert said == service.NO_SOURCE
            assert not broker.manager.accesses
            assert await broker.nothing_left()

    with caplog.at_level(logging.INFO):
        asyncio.run(run())
    assert "Could not open a session: BoxUnavailableError" in caplog.text
    assert "made-up-box-detail" not in caplog.text


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("step", STEPS)
def test_cancelling_while_a_sprite_is_made_leaves_nothing(mode: Mode, step: str) -> None:
    async def run() -> None:
        fly = FakeSprites(SpriteClock())
        broker = Harness(manager=await started(fly), max_sessions_per_employee=1)
        serve_any_sprite(broker)
        async with broker.serving(), broker.ai(mode=mode) as ai:
            stall = Stall(fly, step)

            await abandon(stall.reached, request(ai))

            if step != "fork":
                await eventually(lambda: fly.deleted)
            await eventually(lambda: not fly.records)
            assert not await broker.store.list_all()
            # The same connection still works, and the place under the limit is free again.
            async with asyncio.timeout(5):
                assert await request(ai)

    asyncio.run(run())


@pytest.mark.parametrize("step", STEPS)
def test_hanging_up_while_a_sprite_is_made_leaves_nothing(step: str) -> None:
    async def run() -> None:
        fly = FakeSprites(SpriteClock())
        broker = Harness(manager=await started(fly), max_sessions_per_employee=1)
        serve_any_sprite(broker)
        async with broker.serving():
            stall = Stall(fly, step)

            await hang_up(
                broker, tool_call("request_document", description="contract", task="Check.")
            )

            assert stall.reached.is_set()
            await eventually(lambda: not fly.records)
            assert not await broker.store.list_all()
            async with broker.ai(mode="legacy") as ai, asyncio.timeout(5):
                assert await call(ai, "request_document", description="c", task="Check.")

    asyncio.run(run())
