import asyncio
import json
import logging
import traceback
from pathlib import Path
from uuid import UUID

import httpx2
import pytest
from tests.broker.vaults.support import (
    BODY,
    FLY_AUTH,
    NAME,
    ORIGIN,
    OTHER,
    ROOT,
    SID,
    VAULT_AUTH,
    Harness,
)

from broker.interfaces import VaultManager
from broker.vaults import VaultLifecycleError, VaultSettings

_STEPS = ("get", "fork", "rules", "install", "start", "ready")


def test_settings_use_broker_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROKER_VAULTS_FLY_TOKEN", FLY_AUTH)
    monkeypatch.setenv("BROKER_VAULTS_SERVICE_ARGV", '["/app/serve-vault"]')
    settings = VaultSettings.model_validate({})
    assert settings.fly_token.get_secret_value() == FLY_AUTH
    assert settings.service_argv == ("/app/serve-vault",)
    assert FLY_AUTH not in repr(settings)


def test_creation_order_and_fresh_tokens() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        h.fly.ready_after = 2
        manager: VaultManager = h.manager
        first = await manager.create(SID)
        assert h.fly.calls == ["list", *_STEPS, "ready", "ready"]
        fork = h.fly.requests[2][1]
        assert json.loads(fork.content) == {"id": "v1", "new_sprite_name": NAME}
        install = h.fly.requests[4][1]
        assert json.loads(install.content) == {
            "endpoint": {"port": 8080, "protocol": "http"},
            "process": {
                "argv": ["/app/serve-vault", "--port", "8080"],
                "env": {"VAULT_BROKER_TOKEN": first.token},
            },
            "restart": "always",
        }
        assert first.base_url == ORIGIN
        assert len(first.token) >= 32
        second = await manager.create(OTHER)
        assert second.token != first.token
        assert h.clock.elapsed == 2
        await manager.destroy(SID)
        await manager.destroy(SID)
        await manager.destroy(OTHER)
        assert not h.fly.records

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (404, BODY.encode()),
        (200, b"{}"),
        (200, b'{"rules":[]}'),
        (200, b'{"rules":[{"domain":"*","action":"allow"}]}'),
        (200, b'{"rules":[{"domain":"*","action":"deny","methods":["GET"]}]}'),
        (200, b'{"rules":[{"domain":"*","action":"deny"},{"include":"defaults"}]}'),
        (200, b'{"rules":[],"rules":[{"domain":"*","action":"deny"}]}'),
        (200, b"<html>unreadable</html>"),
    ],
)
def test_invalid_seal_never_gets_a_token_or_starts(status: int, body: bytes) -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()

        async def reply(op: str, _: httpx2.Request, response: httpx2.Response) -> httpx2.Response:
            return httpx2.Response(status, content=body) if op == "rules" else response

        h.fly.hook = reply
        with pytest.raises(VaultLifecycleError):
            await h.manager.create(SID)
        assert h.fly.calls == ["list", "get", "fork", "rules", "delete", "get"]
        assert not h.fly.records

    asyncio.run(scenario())


@pytest.mark.parametrize("step", _STEPS)
@pytest.mark.parametrize("cancel", [False, True])
def test_creation_failure_or_cancellation_at_each_step(step: str, cancel: bool) -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        entered = asyncio.Event()

        async def reply(op: str, req: httpx2.Request, response: httpx2.Response) -> httpx2.Response:
            if op == step and not entered.is_set():
                entered.set()
                if cancel:
                    await asyncio.Event().wait()
                raise httpx2.ReadError(BODY, request=req)
            return response

        h.fly.hook = reply
        creation = asyncio.create_task(h.manager.create(SID))
        await entered.wait()
        if cancel:
            creation.cancel()
            with pytest.raises(asyncio.CancelledError):
                await creation
        else:
            with pytest.raises(VaultLifecycleError):
                await creation
        assert not h.fly.records
        assert h.fly.deleted == ([] if step == "get" else [NAME])

    asyncio.run(scenario())


def test_repeated_cancellation_does_not_interrupt_delete() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        forked, deleting, finish_delete = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def reply(op: str, _: httpx2.Request, response: httpx2.Response) -> httpx2.Response:
            if op == "fork":
                forked.set()
                await asyncio.Event().wait()
            if op == "delete":
                deleting.set()
                await finish_delete.wait()
            return response

        h.fly.hook = reply
        creation = asyncio.create_task(h.manager.create(SID))
        await forked.wait()
        creation.cancel()
        await deleting.wait()
        creation.cancel()
        await asyncio.sleep(0)
        assert not creation.done()
        finish_delete.set()
        with pytest.raises(asyncio.CancelledError):
            await creation
        assert not h.fly.records

    asyncio.run(scenario())


def test_late_fork_after_first_delete_is_collected() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()

        async def reply(
            op: str, request: httpx2.Request, response: httpx2.Response
        ) -> httpx2.Response:
            if op == "fork":
                del h.fly.records[NAME]
                raise httpx2.ReadError(BODY, request=request)
            return response

        h.fly.hook = reply
        with pytest.raises(VaultLifecycleError):
            await h.manager.create(SID)
        assert h.fly.deleted == [NAME]
        h.fly.add(NAME)
        await h.watcher.sweep()
        assert h.fly.deleted == [NAME, NAME]
        assert not h.fly.records

    asyncio.run(scenario())


@pytest.mark.parametrize("step", ["fork", "install", "start"])
def test_error_line_in_a_200_overrides_success(step: str) -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()

        async def reply(op: str, _: httpx2.Request, response: httpx2.Response) -> httpx2.Response:
            if op == step:
                return httpx2.Response(
                    200, content=b'{"type":"error","error":"bad"}\n' + response.content
                )
            return response

        h.fly.hook = reply
        with pytest.raises(VaultLifecycleError):
            await h.manager.create(SID)
        assert h.fly.calls[-3:] == [step, "delete", "get"]
        assert not h.fly.records

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "url",
    [
        ORIGIN.replace("https:", "http:"),
        ORIGIN + ".invalid",
        ORIGIN.replace("://", "://someone@"),
        ORIGIN.replace("://", "://@"),
        ORIGIN + ":443",
        ORIGIN + ":444",
        ORIGIN + "/other",
        ORIGIN + "//",
        ORIGIN + "/%2f",
        ORIGIN + "?next=nowhere",
        ORIGIN + "?",
        ORIGIN + "#",
        ORIGIN + "\n",
        f"https://{NAME}.sprites.app",
        "https://someone-elses-vault.sprites.app/",
        "https://sprites.app",
    ],
)
def test_untrusted_service_urls_fail_closed(url: str) -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        h.fly.public_url = url
        with pytest.raises(VaultLifecycleError):
            await h.manager.create(SID)
        assert h.fly.deleted == [NAME]
        assert not h.fly.records

    asyncio.run(scenario())


def test_short_service_url_is_read_from_answer() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        h.fly.public_url = f"https://{NAME}-a1b2c.sprites.app/"
        access = await h.manager.create(SID)
        assert access.base_url == h.fly.public_url.rstrip("/")

    asyncio.run(scenario())


def test_readiness_has_a_deadline() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        h.fly.never_ready = True
        with pytest.raises(VaultLifecycleError):
            await h.manager.create(SID)
        assert h.clock.elapsed == 75
        assert h.fly.calls.count("ready") == 75
        assert not h.fly.records

    asyncio.run(scenario())


def test_redirect_is_never_followed() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()

        async def reply(op: str, _: httpx2.Request, response: httpx2.Response) -> httpx2.Response:
            if op == "rules":
                return httpx2.Response(302, headers={"Location": f"{ORIGIN}/elsewhere"})
            return response

        h.fly.hook = reply
        with pytest.raises(VaultLifecycleError):
            await h.manager.create(SID)
        assert h.fly.calls[-3:] == ["rules", "delete", "get"]
        assert not h.fly.records

    asyncio.run(scenario())


def test_create_refuses_an_existing_name_and_a_colliding_session() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        h.fly.add(NAME)
        with pytest.raises(VaultLifecycleError):
            await h.manager.create(SID)
        assert h.fly.calls == ["list", "get"]
        assert NAME in h.fly.records
        del h.fly.records[NAME]
        await h.manager.create(SID)
        h.fly.requests.clear()
        collision = UUID(SID.hex[:16] + OTHER.hex[16:-1] + "1")
        with pytest.raises(VaultLifecycleError):
            await h.manager.create(collision)
        with pytest.raises(VaultLifecycleError):
            await h.manager.destroy(collision)
        assert not h.fly.requests
        assert NAME in h.fly.records

    asyncio.run(scenario())


def test_http_details_are_absent_from_logs_repr_and_errors(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def sample_token(_size: int) -> str:
        return VAULT_AUTH

    monkeypatch.setattr("broker.vaults.lifecycle.secrets.token_urlsafe", sample_token)
    caplog.set_level(logging.DEBUG)
    evidence: list[str] = []

    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        access = await h.manager.create(SID)
        evidence.extend((repr(access), repr(h.manager)))
        await h.manager.destroy(SID)

        async def reply(
            op: str, request: httpx2.Request, response: httpx2.Response
        ) -> httpx2.Response:
            if op == "start":
                logging.getLogger("httpx2").info("data %s", FLY_AUTH)
                logging.getLogger("httpcore2.http11").debug("headers %s", ORIGIN)
                raise httpx2.ReadError(f"{ORIGIN} {FLY_AUTH} {VAULT_AUTH} {BODY}", request=request)
            return response

        h.fly.hook = reply
        with pytest.raises(VaultLifecycleError) as error:
            await h.manager.create(SID)
        assert error.value.__context__ is None
        evidence.extend(traceback.format_exception(error.value))

    asyncio.run(scenario())
    evidence.append(caplog.text)
    for sensitive in (FLY_AUTH, VAULT_AUTH, ORIGIN, BODY, f"https://api.sprites.dev{ROOT}"):
        assert sensitive not in "".join(evidence)


def test_settings_come_from_the_env_file_next_to_others(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text(
        f"BROKER_BOX_FOLDER_ID=1\nBROKER_VAULTS_FLY_TOKEN={FLY_AUTH}\n"
        "BROKER_VAULTS_SERVICE_ARGV='[\"serve\"]'\n"
    )
    monkeypatch.chdir(tmp_path)

    settings = VaultSettings.model_validate({})

    assert settings.fly_token.get_secret_value() == FLY_AUTH


def test_destroy_leaves_a_slow_deletion_to_the_watcher() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        await h.manager.create(SID)
        h.fly.delayed_deletes = 1

        await h.manager.destroy(SID)
        assert NAME in h.fly.records

        await h.watcher.sweep()
        assert not h.fly.records

    asyncio.run(scenario())


@pytest.mark.parametrize("entry", ["text", {}, {"name": 5}])
def test_an_unreadable_inventory_stops_startup(entry: object) -> None:
    async def scenario() -> None:
        h = Harness()

        async def reply(op: str, _: httpx2.Request, response: httpx2.Response) -> httpx2.Response:
            return httpx2.Response(200, json={"sprites": [entry]}) if op == "list" else response

        h.fly.hook = reply
        with pytest.raises(VaultLifecycleError):
            await h.manager.startup()

    asyncio.run(scenario())


def test_slow_steps_get_more_time_than_reads() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        await h.manager.create(SID)
        limits = {op: request.extensions["timeout"]["read"] for op, request in h.fly.requests}
        assert limits["fork"] == limits["start"] == 45
        assert limits["rules"] == limits["list"] == 10

    asyncio.run(scenario())
