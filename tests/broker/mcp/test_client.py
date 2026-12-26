"""The vault client alone, against the fake vault and against vaults that misbehave."""

import asyncio
import gzip
import logging
import traceback
from collections.abc import Callable, Coroutine
from typing import Any

import httpx2
import pytest
from tests.broker.mcp.harness import serve
from tests.fakes import samples
from tests.fakes.broker import FakeBroker
from tests.fakes.vault import FakeVault

from broker.interfaces import (
    VaultAccess,
    VaultClient,
    VaultConflictError,
    VaultUnavailableError,
)
from broker.mcp import HttpVaultClient, client
from contracts import AnswerRequest, SessionStatus

TOKEN = "made-up-vault-token"  # noqa: S105
ADDRESS = "https://vault-made-up.test"
VAULT = VaultAccess(ADDRESS, TOKEN)
ANSWER = AnswerRequest(answer="made-up answer")

Call = Callable[[VaultClient, VaultAccess], Coroutine[Any, Any, object]]
CALLS: dict[str, Call] = {
    "ingest": lambda vaults, vault: vaults.ingest(vault, FakeBroker().ingest_request()),
    "release": lambda vaults, vault: vaults.release(vault),
    "submit_answer": lambda vaults, vault: vaults.submit_answer(vault, ANSWER),
    "receipt": lambda vaults, vault: vaults.receipt(vault),
}

Handler = Callable[[httpx2.Request], httpx2.Response]


def mocked(handler: Handler) -> HttpVaultClient:
    return HttpVaultClient(httpx2.MockTransport(handler))


def test_makes_each_call_of_the_contract() -> None:
    async def run() -> None:
        fake = FakeVault(TOKEN)
        broker = FakeBroker()
        vaults: VaultClient = HttpVaultClient(httpx2.ASGITransport(app=fake.app))

        await vaults.ingest(VAULT, broker.ingest_request())
        assert fake.ingested == broker.ingest_request()
        assert (await vaults.release(VAULT)).status is SessionStatus.IN_REVIEW
        fake.approve(samples.read("approved.txt"))
        assert (await vaults.release(VAULT)).text == samples.read("approved.txt")
        await vaults.submit_answer(VAULT, ANSWER)
        assert fake.answer == ANSWER.answer
        assert (await vaults.receipt(VAULT)).session_id == broker.session_id

    asyncio.run(run())


@pytest.mark.parametrize("call", ["ingest", "submit_answer", "receipt"])
def test_409_is_a_conflict(call: str) -> None:
    vaults = mocked(lambda _: httpx2.Response(409))

    with pytest.raises(VaultConflictError):
        asyncio.run(CALLS[call](vaults, VAULT))


def refuse_to_connect(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError(f"cannot reach {request.url} with {request.headers}")


def explode(request: httpx2.Request) -> httpx2.Response:
    raise RuntimeError(f"{request.url} {request.headers} {request.content!r}")


def status(code: int) -> Handler:
    return lambda _: httpx2.Response(code, text=f"{ADDRESS} {TOKEN}")


BROKEN: dict[str, Handler] = {
    "no connection": refuse_to_connect,
    "a crash": explode,
    "401": status(401),
    "422": status(422),
    "500": status(500),
    "the wrong success": status(203),
}


def assert_says_nothing(error: BaseException) -> None:
    assert error.__context__ is None
    assert error.__cause__ is None
    shown = "".join(traceback.format_exception_only(error))
    for private in (ADDRESS, "vault-made-up", TOKEN, "made-up answer", "Acme"):
        assert private not in shown


@pytest.mark.parametrize("broken", BROKEN)
@pytest.mark.parametrize("call", CALLS)
def test_anything_else_is_unavailable_and_says_nothing(call: str, broken: str) -> None:
    with pytest.raises(VaultUnavailableError) as error:
        asyncio.run(CALLS[call](mocked(BROKEN[broken]), VAULT))

    assert_says_nothing(error.value)


@pytest.mark.parametrize("call", ["release", "receipt"])
def test_an_unreadable_answer_is_not_quoted(call: str) -> None:
    vaults = mocked(lambda _: httpx2.Response(200, text='{"status": "Acme Corp"}'))

    with pytest.raises(VaultUnavailableError) as error:
        asyncio.run(CALLS[call](vaults, VAULT))

    assert_says_nothing(error.value)


@pytest.mark.parametrize("address", ["https://[", "no scheme", ""])
def test_a_bad_address_is_unavailable(address: str) -> None:
    with pytest.raises(VaultUnavailableError) as error:
        asyncio.run(HttpVaultClient().release(VaultAccess(address, TOKEN)))

    assert_says_nothing(error.value)


def test_a_token_that_cannot_be_sent_is_not_quoted() -> None:
    vault = VaultAccess(ADDRESS, f"{TOKEN}-\u00f6\u00e4")

    with pytest.raises(VaultUnavailableError) as error:
        asyncio.run(mocked(status(200)).release(vault))

    assert_says_nothing(error.value)


def test_refuses_a_compressed_answer() -> None:
    # Well formed once unpacked, so only the refusal to unpack it can fail the call.
    body = gzip.compress(b'{"status": "in_review"}')
    vaults = mocked(
        lambda _: httpx2.Response(200, headers={"Content-Encoding": "gzip"}, content=body)
    )

    with pytest.raises(VaultUnavailableError):
        asyncio.run(vaults.release(VAULT))


def test_follows_no_redirect() -> None:
    asked: list[str] = []

    def redirect(request: httpx2.Request) -> httpx2.Response:
        asked.append(request.url.host)
        return httpx2.Response(307, headers={"Location": "https://elsewhere.test/release"})

    with pytest.raises(VaultUnavailableError):
        asyncio.run(mocked(redirect).release(VAULT))

    assert asked == ["vault-made-up.test"]


def test_limits_the_size_of_an_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    body = b'{"status": "in_review"}'
    vaults = mocked(lambda _: httpx2.Response(200, content=body))
    monkeypatch.setattr(client, "MAX_RESPONSE_BYTES", len(body))
    assert asyncio.run(vaults.release(VAULT)).status is SessionStatus.IN_REVIEW
    monkeypatch.setattr(client, "MAX_RESPONSE_BYTES", len(body) - 1)

    with pytest.raises(VaultUnavailableError):
        asyncio.run(vaults.release(VAULT))


def test_gives_up_on_a_vault_that_does_not_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    async def hang(_: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(60)
        return httpx2.Response(204)

    monkeypatch.setattr(client, "_CALL_DEADLINE", 0.1)
    vaults = HttpVaultClient(httpx2.MockTransport(hang))

    async def run() -> None:
        async with asyncio.timeout(5):
            with pytest.raises(VaultUnavailableError):
                await vaults.submit_answer(VAULT, ANSWER)

    asyncio.run(run())


def test_sets_a_timeout_on_each_read_and_write() -> None:
    timeouts: list[object] = []

    def note(request: httpx2.Request) -> httpx2.Response:
        timeouts.append(request.extensions["timeout"])
        return httpx2.Response(204)

    asyncio.run(mocked(note).submit_answer(VAULT, ANSWER))

    assert timeouts == [{"connect": 10.0, "read": 10.0, "write": 10.0, "pool": 10.0}]


def test_cancelling_a_call_is_not_turned_into_an_error() -> None:
    async def hang(_: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(60)
        return httpx2.Response(204)

    async def run() -> None:
        vaults = HttpVaultClient(httpx2.MockTransport(hang))
        task = asyncio.create_task(vaults.submit_answer(VAULT, ANSWER))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())


def test_over_a_real_connection_uses_no_proxy_and_logs_nothing_private(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Nothing listens on port 1, so a call that used the proxy would fail.
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    for name in ("NO_PROXY", "no_proxy", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)

    async def run() -> str:
        fake = FakeVault(TOKEN)
        async with serve(fake.app) as address:
            caplog.clear()
            vaults = HttpVaultClient()
            await vaults.ingest(VaultAccess(address, TOKEN), FakeBroker().ingest_request())
            await vaults.release(VaultAccess(address, TOKEN))
        return address

    with caplog.at_level(logging.DEBUG):
        address = asyncio.run(run())
    client_records = [r for r in caplog.records if r.name.startswith(("httpx2", "httpcore2"))]

    assert not client_records
    assert TOKEN not in caplog.text
    assert address.removeprefix("http://") not in "".join(
        r.getMessage() for r in caplog.records if not r.name.startswith("uvicorn")
    )


def test_other_http_calls_are_still_logged(caplog: pytest.LogCaptureFixture) -> None:
    async def run() -> None:
        await mocked(status(204)).submit_answer(VAULT, ANSWER)
        transport = httpx2.MockTransport(status(200))
        async with httpx2.AsyncClient(transport=transport) as other:
            await other.get("https://somewhere.test/")

    with caplog.at_level(logging.INFO, logger="httpx2"):
        asyncio.run(run())

    assert "somewhere.test" in caplog.text
    assert "vault-made-up" not in caplog.text


def test_calls_to_one_vault_wait_for_each_other_and_others_do_not() -> None:
    async def run() -> None:
        running: dict[str, int] = {}
        peak: dict[str, int] = {}

        async def slow(sent: httpx2.Request) -> httpx2.Response:
            host = sent.url.host
            running[host] = running.get(host, 0) + 1
            peak[host] = max(peak.get(host, 0), running[host])
            await asyncio.sleep(0.02)
            running[host] -= 1
            return httpx2.Response(200, json={"status": "in_review"})

        vaults = HttpVaultClient(httpx2.MockTransport(slow))
        other = VaultAccess("https://other.test", TOKEN)
        async with asyncio.timeout(5):
            await asyncio.gather(*(vaults.release(vault) for vault in [VAULT, other] * 10))

        assert peak == {"vault-made-up.test": 2, "other.test": 2}

    asyncio.run(run())


def test_waiting_for_a_place_counts_against_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client, "_CALL_DEADLINE", 0.1)

    async def run() -> None:
        async def hang(_: httpx2.Request) -> httpx2.Response:
            await asyncio.sleep(60)
            raise AssertionError

        vaults = HttpVaultClient(httpx2.MockTransport(hang))
        async with asyncio.timeout(5):
            results = await asyncio.gather(
                *(vaults.release(VAULT) for _ in range(6)), return_exceptions=True
            )

        assert [type(result) for result in results] == [VaultUnavailableError] * 6

    asyncio.run(run())


def test_a_receipt_does_not_wait_for_slow_reads() -> None:
    async def run() -> None:
        reading = asyncio.Event()
        fake = FakeVault(TOKEN)
        broker = FakeBroker()
        await HttpVaultClient(httpx2.ASGITransport(app=fake.app)).ingest(
            VAULT, broker.ingest_request()
        )
        real = httpx2.ASGITransport(app=fake.app)

        async def slow_release(sent: httpx2.Request) -> httpx2.Response:
            if sent.url.path == "/release":
                reading.set()
                await asyncio.sleep(60)
            return await real.handle_async_request(sent)

        vaults = HttpVaultClient(httpx2.MockTransport(slow_release))
        reads = [asyncio.create_task(vaults.release(VAULT)) for _ in range(5)]
        await reading.wait()
        async with asyncio.timeout(1):
            assert (await vaults.receipt(VAULT)).session_id == broker.session_id
        for read in reads:
            read.cancel()
        await asyncio.wait(reads)

    asyncio.run(run())


def test_a_receipt_has_its_own_small_limit() -> None:
    vaults = mocked(lambda _: httpx2.Response(200, content=b" " * (client.MAX_RECEIPT_BYTES + 1)))

    with pytest.raises(VaultUnavailableError):
        asyncio.run(vaults.receipt(VAULT))
