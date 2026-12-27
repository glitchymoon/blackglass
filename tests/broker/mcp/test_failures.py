"""Every way a call can fail or be abandoned, and the limit, the wait and final sessions."""

import asyncio
import gc
import time
from collections.abc import Callable
from datetime import timedelta
from uuid import UUID

import httpx2
import pytest
from mcp.client import Client
from tests.broker.mcp import harness
from tests.broker.mcp.harness import (
    MODES,
    ONE,
    TWO,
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
from tests.fakes import samples

from broker.interfaces import Session
from broker.mcp import InMemorySessionStore, McpSettings, service
from contracts import ReleaseResponse, SessionStatus

APPROVED = samples.read("approved.txt")
SENSITIVE = "made-up-error-text-naming-Acme-Corp"


@pytest.fixture(autouse=True)
def quick_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "POLL_SECONDS", 0.05)


class FailingStore(InMemorySessionStore):
    async def add(self, session: Session) -> None:
        raise RuntimeError(SENSITIVE)


def answer_ingest(broker: Harness, status: int) -> None:
    async def fault(call: httpx2.Request) -> httpx2.Response | None:
        return httpx2.Response(status, text=SENSITIVE) if call.url.path == "/ingest" else None

    broker.network.fault = fault


def break_source(broker: Harness) -> None:
    broker.source.error = RuntimeError(SENSITIVE)


def match_nothing(broker: Harness) -> None:
    broker.source.document = None


def break_create(broker: Harness) -> None:
    broker.manager.create_error = RuntimeError(SENSITIVE)


def break_signer(broker: Harness) -> None:
    broker.signer.error = RuntimeError(SENSITIVE)


def fetch_an_empty_file(broker: Harness) -> None:
    assert broker.source.document
    broker.source.document = type(broker.source.document)(name=harness.FILE_NAME, content=b"")


def refuse_ingest(broker: Harness) -> None:
    answer_ingest(broker, 500)


def conflict_on_ingest(broker: Harness) -> None:
    answer_ingest(broker, 409)


def break_ingest_and_destroy(broker: Harness) -> None:
    answer_ingest(broker, 500)
    broker.manager.destroy_error = RuntimeError(SENSITIVE)


@pytest.mark.parametrize(
    ("break_it", "message", "vaults_made"),
    [
        (break_source, service.NO_SOURCE, 0),
        (match_nothing, service.NO_MATCH, 0),
        (break_create, service.NOT_OPENED, 1),
        (break_signer, service.NOT_OPENED, 1),
        (fetch_an_empty_file, service.NOT_OPENED, 1),
        (refuse_ingest, service.NOT_OPENED, 1),
        (conflict_on_ingest, service.NOT_OPENED, 1),
    ],
)
def test_a_failure_cleans_up(
    break_it: Callable[[Harness], None],
    message: str,
    vaults_made: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def run() -> None:
        async with Harness(max_sessions_per_employee=1).serving() as broker, broker.ai() as ai:
            break_it(broker)

            said = await refusal(ai, "request_document", description="the contract", task="Check.")

            assert said == message
            assert len(broker.manager.accesses) == vaults_made
            assert len(broker.manager.destroyed) == vaults_made
            assert await broker.nothing_left()

    asyncio.run(run())
    assert SENSITIVE not in caplog.text


def test_wrong_guesses_at_a_title_run_out(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(service, "monotonic", lambda: now[0])

    async def run() -> None:
        async with Harness().serving() as broker, broker.ai() as ai, broker.ai(TWO) as other:
            document, broker.source.document = broker.source.document, None
            for _ in range(service.MAX_MISSES):
                said = await refusal(ai, "request_document", description="Acme", task="Check.")
                assert said == service.NO_MATCH
            broker.source.document = document

            # Even a right guess now gives nothing away, and the file store is not asked.
            asked = len(broker.source.fetched)
            said = await refusal(ai, "request_document", description="Acme", task="Check.")
            assert said == service.TOO_MANY_MISSES
            assert len(broker.source.fetched) == asked

            await request(other)
            now[0] += 601
            await request(ai)

    asyncio.run(run())


def test_cancelled_requests_count_as_guesses_and_opened_ones_do_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "MAX_MISSES", 2)

    async def run() -> None:
        async with Harness().serving() as broker, broker.ai() as ai, broker.ai(TWO) as other:
            for _ in range(2):
                # Only a right guess gets as far as a vault, so stopping here would tell.
                stall = Stall(broker, "create")
                await abandon(stall.reached, request(ai))
                await eventually(lambda: not broker.manager.live)
            broker.manager.before_ready = None
            said = await refusal(ai, "request_document", description="Acme", task="Check.")
            assert said == service.TOO_MANY_MISSES

            for _ in range(3):
                session_id = await request(other)
                await broker.store.remove(UUID(session_id))

    asyncio.run(run())


def test_a_session_that_cannot_be_stored_leaves_no_vault() -> None:
    async def run() -> None:
        async with Harness(FailingStore()).serving() as broker, broker.ai() as ai:
            said = await refusal(ai, "request_document", description="the contract", task="Check.")

            assert said == service.NOT_OPENED
            assert len(broker.manager.destroyed) == 1
            assert await broker.nothing_left()

    asyncio.run(run())


def test_a_vault_that_will_not_die_still_loses_its_session(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai() as ai:
            break_ingest_and_destroy(broker)

            said = await refusal(ai, "request_document", description="the contract", task="Check.")

            assert said == service.NOT_OPENED
            assert not await broker.store.list_all()

    asyncio.run(run())
    assert "Could not destroy a vault: RuntimeError" in caplog.text
    assert SENSITIVE not in caplog.text


class Stall:
    """Makes one step of opening a session hang, and says when a call has reached it."""

    def __init__(self, broker: Harness, step: str) -> None:
        self.reached = asyncio.Event()

        async def hang() -> None:
            self.reached.set()
            await asyncio.sleep(60)

        async def hang_on_ingest(call: httpx2.Request) -> httpx2.Response | None:
            if call.url.path == "/ingest":
                await hang()
            return None

        if step == "create":
            broker.manager.before_ready = hang
        else:
            broker.network.fault = hang_on_ingest


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("step", ["create", "ingest"])
def test_a_cancelled_request_cleans_up(mode: Mode, step: str) -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai(mode=mode) as ai:
            stall = Stall(broker, step)

            await abandon(stall.reached, request(ai))

            await eventually(lambda: broker.manager.destroyed)
            assert await broker.nothing_left()

    asyncio.run(run())


def test_an_error_while_a_cancelled_vault_stops_is_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai() as ai:
            reached = asyncio.Event()

            async def fail_when_cancelled() -> None:
                reached.set()
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    raise RuntimeError(SENSITIVE) from None

            broker.manager.before_ready = fail_when_cancelled

            await abandon(reached, request(ai))

            await eventually(lambda: broker.manager.destroyed)
            assert await broker.nothing_left()
        # asyncio reports an error that nobody looked at only once its task is collected.
        gc.collect()

    asyncio.run(run())
    assert SENSITIVE not in caplog.text


@pytest.mark.parametrize("step", ["create", "ingest"])
def test_a_dropped_connection_cleans_up(step: str) -> None:
    async def run() -> None:
        async with Harness().serving() as broker:
            stall = Stall(broker, step)

            await hang_up(
                broker, tool_call("request_document", description="the contract", task="Check.")
            )

            assert stall.reached.is_set()
            await eventually(lambda: broker.manager.destroyed)
            assert await broker.nothing_left()

    asyncio.run(run())


async def polls_have_stopped(broker: Harness) -> bool:
    await asyncio.sleep(1)
    before = broker.network.paths.count("/release")
    await asyncio.sleep(0.5)
    return broker.network.paths.count("/release") == before


def test_waiting_stops_when_the_connection_drops() -> None:
    async def run() -> None:
        async with Harness().serving() as broker:
            async with broker.ai() as ai:
                session_id = await request(ai)

            await hang_up(broker, tool_call("get_approved_context", session_id=session_id))

            assert "/release" in broker.network.paths
            assert await polls_have_stopped(broker)

    asyncio.run(run())


@pytest.mark.parametrize("mode", MODES)
def test_waiting_stops_when_the_call_is_cancelled(mode: Mode) -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai(mode=mode) as ai:
            session_id = await request(ai)
            polling = asyncio.Event()

            async def note(call: httpx2.Request) -> None:
                polling.set()

            broker.network.fault = note

            await abandon(polling, ai.call_tool("get_approved_context", {"session_id": session_id}))

            assert await polls_have_stopped(broker)

    asyncio.run(run())


def test_the_wait_is_45_seconds_unless_set_shorter() -> None:
    assert Harness().settings.wait_seconds == 45
    with pytest.raises(ValueError, match="wait_seconds"):
        McpSettings(
            public_url=harness.PUBLIC_URL,
            company_terms_file=samples.DEMO / "company_terms.json",
            wait_seconds=46,
        )


def test_waits_for_the_employee_and_polls_gently(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "POLL_SECONDS", 0.2)

    async def run() -> None:
        async with Harness(wait_seconds=1).serving() as broker, broker.ai() as ai:
            session_id = await request(ai)

            started = time.monotonic()
            async with asyncio.timeout(5):
                waited = await call(ai, "get_approved_context", session_id=session_id)

            assert waited == {"status": "in_review", "text": None}
            assert 1 <= time.monotonic() - started < 3
            assert 3 <= broker.network.paths.count("/release") <= 6

    asyncio.run(run())


def test_the_default_wait_outlasts_a_slow_employee() -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai() as ai:
            session_id = await request(ai)
            waiting = asyncio.create_task(call(ai, "get_approved_context", session_id=session_id))

            await asyncio.sleep(1.5)
            assert not waiting.done()
            broker.vault(session_id).approve(APPROVED)

            async with asyncio.timeout(5):
                assert (await waiting)["status"] == "approved"

    asyncio.run(run())


def test_a_hung_vault_does_not_stretch_the_wait() -> None:
    async def run() -> None:
        async with Harness(wait_seconds=0.5).serving() as broker, broker.ai() as ai:
            session_id = await request(ai)

            async def hang(call: httpx2.Request) -> None:
                await asyncio.sleep(60)

            broker.network.fault = hang

            async with asyncio.timeout(5):
                said = await refusal(ai, "get_approved_context", session_id=session_id)

            assert said == service.NO_ANSWER_FROM_VAULT

    asyncio.run(run())


def test_a_session_removed_during_the_wait_is_gone() -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai() as ai:
            session_id = await request(ai)
            waiting = asyncio.create_task(
                refusal(ai, "get_approved_context", session_id=session_id)
            )
            await eventually(lambda: "/release" in broker.network.paths)

            [session] = await broker.store.list_all()
            await broker.store.remove(session.session_id)

            async with asyncio.timeout(5):
                assert await waiting == service.NO_SESSION

    asyncio.run(run())


@pytest.mark.parametrize("tool", ["get_approved_context", "submit_answer"])
def test_an_unreachable_vault(tool: str) -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai() as ai:
            session_id = await request(ai)
            arguments = {"session_id": session_id}
            if tool == "submit_answer":
                arguments["answer"] = "x"

            broker.network.hosts.clear()
            assert await refusal(ai, tool, **arguments) == service.NO_ANSWER_FROM_VAULT

            # The vault was destroyed, and the session went with it, while the call was on its way.
            async def destroyed(call: httpx2.Request) -> None:
                for session in await broker.store.list_all():
                    await broker.store.remove(session.session_id)

            broker.network.fault = destroyed
            assert await refusal(ai, tool, **arguments) == service.NO_SESSION

    asyncio.run(run())


def report(broker: Harness, status: SessionStatus) -> None:
    """Make the fake vault report a status that it has no way of reaching."""

    async def fault(call: httpx2.Request) -> httpx2.Response | None:
        if call.url.path == "/answer":
            return httpx2.Response(409)
        text = APPROVED if status is SessionStatus.APPROVED else None
        body = ReleaseResponse(status=status, text=text).model_dump_json()
        return httpx2.Response(200, content=body)

    broker.network.fault = fault


async def end(broker: Harness, ai: Client, session_id: str, status: SessionStatus) -> None:
    vault = broker.vault(session_id)
    if status is SessionStatus.EXPIRED:
        later = broker.manager.clock() + timedelta(minutes=30)
        broker.manager.clock = lambda: later
    elif status is SessionStatus.CLOSED:
        vault.approve(APPROVED)
        await call(ai, "submit_answer", session_id=session_id, answer="x")
        vault.finish()
    else:
        report(broker, status)


@pytest.mark.parametrize(
    "status",
    [SessionStatus.REJECTED, SessionStatus.EXPIRED, SessionStatus.FAILED, SessionStatus.CLOSED],
)
def test_a_finished_session_says_how_it_ended(status: SessionStatus) -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai() as ai:
            session_id = await request(ai)
            await end(broker, ai, session_id, status)

            async with asyncio.timeout(5):
                result = await call(ai, "get_approved_context", session_id=session_id)
            said = await refusal(ai, "submit_answer", session_id=session_id, answer="x")

            assert result == {"status": status.value, "text": None}
            assert said == service.NOT_TAKEN[status]

    asyncio.run(run())


@pytest.mark.parametrize("status", SessionStatus)
def test_every_refused_answer_has_its_own_advice(status: SessionStatus) -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai() as ai:
            session_id = await request(ai)
            report(broker, status)

            said = await refusal(ai, "submit_answer", session_id=session_id, answer="x")

            assert said == service.NOT_TAKEN[status]

    asyncio.run(run())


def test_an_answer_cannot_be_sent_before_approval() -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai() as ai:
            session_id = await request(ai)

            said = await refusal(ai, "submit_answer", session_id=session_id, answer="x")

            assert said == service.NOT_TAKEN[SessionStatus.IN_REVIEW]
            assert "not approved" in said
            assert broker.vault(session_id).answer is None

    asyncio.run(run())


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("request_document", {"description": "", "task": "Check."}),
        ("request_document", {"description": "the contract", "task": ""}),
        ("request_document", {"description": "x" * 501, "task": "Check."}),
    ],
)
def test_bad_arguments_stop_before_anything_happens(tool: str, arguments: dict[str, str]) -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai() as ai:
            assert (await ai.call_tool(tool, arguments)).is_error
            assert not broker.source.fetched
            assert not broker.manager.accesses

    asyncio.run(run())


@pytest.mark.parametrize("answer", ["", "x" * 200_001])
def test_a_bad_answer_never_reaches_the_vault(answer: str) -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai() as ai:
            session_id = await request(ai)
            broker.vault(session_id).approve("Approved.")

            assert (
                await ai.call_tool("submit_answer", {"session_id": session_id, "answer": answer})
            ).is_error
            assert broker.vault(session_id).answer is None
            await call(ai, "submit_answer", session_id=session_id, answer="Fine.")

    asyncio.run(run())


def test_each_employee_has_few_open_sessions() -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai(ONE) as ai, broker.ai(TWO) as other:
            first = await request(ai)
            await request(ai)

            said = await refusal(ai, "request_document", description="contract", task="Check.")

            assert said == service.TOO_MANY
            assert len(broker.manager.accesses) == 2
            await request(other)
            [session] = [s for s in await broker.store.list_all() if str(s.session_id) == first]
            await broker.store.remove(session.session_id)
            await request(ai)

    asyncio.run(run())


def test_calls_made_at_once_cannot_pass_the_limit() -> None:
    async def run() -> None:
        async with Harness(max_sessions_per_employee=2).serving() as broker, broker.ai() as ai:

            async def slow() -> None:
                await asyncio.sleep(0.3)

            broker.manager.before_ready = slow

            results = await asyncio.gather(
                *(
                    ai.call_tool("request_document", {"description": "contract", "task": "Check."})
                    for _ in range(5)
                )
            )

            assert sorted(result.is_error for result in results) == [False, False, True, True, True]
            assert len(broker.manager.accesses) == 2

    asyncio.run(run())


def test_the_limit_counts_a_session_being_opened_only_once() -> None:
    async def run() -> None:
        async with Harness(max_sessions_per_employee=2).serving() as broker, broker.ai() as ai:
            stall = Stall(broker, "ingest")
            # Stored already, and still being opened.
            first = asyncio.create_task(request(ai))
            async with asyncio.timeout(5):
                await stall.reached.wait()
            broker.network.fault = None

            await request(ai)

            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first

    asyncio.run(run())
