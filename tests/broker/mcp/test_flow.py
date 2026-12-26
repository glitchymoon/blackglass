"""The whole flow, login, and what one employee or the AI tool can never get."""

import asyncio
import io
import json
import logging
from uuid import UUID, uuid4

import httpx2
import pytest
from mcp.client import Client
from tests.broker.mcp import harness
from tests.broker.mcp.harness import (
    FILE_NAME,
    INITIALIZE,
    MODES,
    ONE,
    PUBLIC_URL,
    TWO,
    Harness,
    Mode,
    call,
    handshake,
    post,
    refusal,
    request,
    tool_call,
)
from tests.fakes import samples
from tests.fakes.vault import SAMPLE_SECRET, SAMPLE_VALUES

from broker.mcp import service

APPROVED = samples.read("approved.txt")
ANSWER = samples.read("answer.txt")
ORIGINALS = (
    *SAMPLE_VALUES,
    SAMPLE_SECRET,
    *(term.value for term in samples.company_terms()),
    FILE_NAME,
    "Project Falcon agreement",
)


@pytest.fixture(autouse=True)
def quick_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "POLL_SECONDS", 0.05)


async def whole_flow(broker: Harness, ai: Client) -> list[str]:
    """Run one session to its end, and return everything the AI tool was sent."""
    seen: list[str] = []

    async def tool(name: str, **arguments: str) -> dict[str, object]:
        result = await ai.call_tool(name, arguments)
        seen.append(result.model_dump_json())
        return result.structured_content or {}

    link = await tool(
        "request_document", description="the client contract", task="Summarize the risks."
    )
    session_id = str(link["session_id"])
    assert link == {"session_id": session_id, "approval_url": f"{PUBLIC_URL}/sessions/{session_id}"}

    vault = broker.vault(session_id)
    assert vault.ingested is not None
    assert vault.ingested.session_id == UUID(session_id)
    assert vault.ingested.employee_id == "employee-1"
    assert vault.ingested.task == "Summarize the risks."
    assert vault.ingested.document == samples.read("contract.txt").encode()
    assert vault.ingested.company_terms == samples.company_terms()
    assert vault.ingested.ticket_public_key == broker.signer.pem

    waiting = asyncio.create_task(tool("get_approved_context", session_id=session_id))
    await harness.eventually(lambda: "/release" in broker.network.paths)
    assert not waiting.done()
    vault.approve(APPROVED)
    assert await waiting == {"status": "approved", "text": APPROVED}

    submitted = await tool("submit_answer", session_id=session_id, answer=ANSWER)
    assert submitted == {"status": "answered", "approval_url": link["approval_url"]}
    assert vault.answer == ANSWER
    answered = await tool("get_approved_context", session_id=session_id)
    assert answered == {"status": "answered", "text": None}

    vault.finish()
    closed = await tool("get_approved_context", session_id=session_id)
    assert closed == {"status": "closed", "text": None}

    await broker.manager.destroy(UUID(session_id))
    await broker.store.remove(UUID(session_id))
    await tool("get_approved_context", session_id=session_id)
    assert service.NO_SESSION in seen[-1]
    return seen


@pytest.mark.parametrize("mode", MODES)
def test_the_whole_flow_sends_the_ai_nothing_private(mode: Mode) -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai(mode=mode) as ai:
            assert (ai.protocol_version < "2026-01-01") is (mode == "legacy")
            seen = await whole_flow(broker, ai)

        access = broker.manager.accesses[0]
        private = [*ORIGINALS, access.token, access.base_url, "vault-1", "restored"]
        private += [line for line in samples.read("restored.txt").splitlines() if "Acme" in line]
        for result in seen:
            assert not [value for value in private if value in result]

    asyncio.run(run())


@pytest.mark.parametrize("mode", MODES)
def test_nothing_private_reaches_the_logs(mode: Mode, caplog: pytest.LogCaptureFixture) -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai(mode=mode) as ai:
            await whole_flow(broker, ai)

    with caplog.at_level(logging.DEBUG):
        asyncio.run(run())

    # The package's client is the AI tool's side of the wire, so it may log what it receives.
    broker_side = [r for r in caplog.records if not r.name.startswith(("mcp.client", "client"))]
    logged = "\n".join(logging.Formatter().format(record) for record in broker_side)
    # Otherwise the check below could pass because nothing was captured.
    assert broker_side
    assert not [r for r in broker_side if r.name.startswith("mcp.")]
    private = [
        *ORIGINALS,
        ONE,
        "made-up-vault-token",
        "vault-1.test",
        APPROVED.splitlines()[0],
        ANSWER.splitlines()[0],
    ]
    assert not [value for value in private if value in logged]


def test_leaves_logging_to_the_app(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(**_: object) -> None:
        raise AssertionError("the connector configured the process's logging")

    monkeypatch.setattr(logging, "basicConfig", refuse)

    Harness()


def test_the_tools_tell_the_ai_what_to_do() -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai() as ai:
            tools = {tool.name: tool for tool in (await ai.list_tools()).tools}

        assert set(tools) == {"request_document", "get_approved_context", "submit_answer"}
        asks = tools["request_document"]
        assert "Give the employee that link and wait" in (asks.description or "")
        described = asks.input_schema["properties"]["description"]["description"]
        assert "Describe only the file, not what you want to do with it." in described
        assert set(asks.input_schema["required"]) == {"description", "task"}
        context = tools["get_approved_context"].description or ""
        assert "Keep them exactly as written" in context
        assert "Put your whole answer through submit_answer" in context
        answer = tools["submit_answer"].description or ""
        assert "You will not see the finished answer" in answer
        for tool in tools.values():
            assert "employee_id" not in tool.input_schema["properties"]

    asyncio.run(run())


@pytest.mark.parametrize("mode", MODES)
def test_another_employee_cannot_use_wait_on_or_detect_a_session(mode: Mode) -> None:
    async def run() -> None:
        async with (
            Harness().serving() as broker,
            broker.ai(ONE, mode) as owner,
            broker.ai(TWO, mode) as other,
        ):
            session_id = await request(owner)

            async def try_it(target: str) -> tuple[str, str]:
                # Well under the 45 seconds that waiting on a real session takes.
                async with asyncio.timeout(5):
                    return (
                        await refusal(other, "get_approved_context", session_id=target),
                        await refusal(other, "submit_answer", session_id=target, answer="x"),
                    )

            calls_before = len(broker.network.paths)
            missing = (service.NO_SESSION, service.NO_SESSION)
            assert await try_it(session_id) == missing
            assert await try_it(str(uuid4())) == missing
            assert await try_it("not-a-session-id") == missing
            broker.vault(session_id).approve(APPROVED)
            assert await try_it(session_id) == missing
            assert len(broker.network.paths) == calls_before

            approved = await call(owner, "get_approved_context", session_id=session_id)
            assert approved["text"] == APPROVED

    asyncio.run(run())


def test_an_mcp_session_cannot_be_used_with_another_token() -> None:
    async def run() -> None:
        async with (
            Harness().serving() as broker,
            httpx2.AsyncClient(trust_env=False, timeout=10) as http,
        ):
            async with broker.ai(ONE) as ai:
                session_id = await request(ai)
            broker.vault(session_id).approve(APPROVED)
            headers = await handshake(broker, http, ONE)
            ask = tool_call("get_approved_context", session_id=session_id)

            stolen = await post(broker, http, ask, TWO, **headers)
            made_up = {**headers, "Mcp-Session-Id": uuid4().hex}
            unknown = await post(broker, http, ask, TWO, **made_up)

            assert stolen.status_code == unknown.status_code == 404
            assert stolen.json() == unknown.json()
            own = await post(broker, http, ask, ONE, **headers)
            assert own.status_code == 200
            assert "approved" in own.text

    asyncio.run(run())


def test_a_token_that_changes_hands_loses_its_mcp_session() -> None:
    async def run() -> None:
        async with Harness().serving() as broker, broker.ai(mode="legacy") as ai:
            session_id = await request(ai)
            # The same token now names someone else, in an MCP session that is already open.
            broker.login.employees[ONE] = "employee-9"

            with pytest.raises(Exception, match="Session not found"):
                await ai.call_tool("get_approved_context", {"session_id": session_id})

    asyncio.run(run())


@pytest.mark.parametrize(
    "authorization", [None, "Bearer", "Bearer wrong", f"Bearer {ONE}x", f"Basic {ONE}", ONE]
)
@pytest.mark.parametrize("method", ["POST", "GET", "DELETE"])
def test_every_request_needs_a_good_token(method: str, authorization: str | None) -> None:
    async def run() -> None:
        headers = {} if authorization is None else {"Authorization": authorization}
        async with (
            Harness().serving() as broker,
            httpx2.AsyncClient(trust_env=False, timeout=10) as http,
        ):
            response = await http.request(method, broker.url, json=INITIALIZE, headers=headers)

        assert response.status_code == 401
        assert "mcp-session-id" not in response.headers
        assert response.headers["www-authenticate"].startswith("Bearer ")
        assert not broker.source.fetched

    asyncio.run(run())


MODERN = {"MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "tools/list"}


@pytest.mark.parametrize("era", [{}, MODERN], ids=["legacy", "modern"])
@pytest.mark.parametrize(
    ("headers", "status"),
    [({"Host": "evil.example"}, 421), ({"Origin": "https://evil.example"}, 403)],
)
def test_refuses_dns_rebinding(era: dict[str, str], headers: dict[str, str], status: int) -> None:
    async def run() -> None:
        async with (
            Harness().serving() as broker,
            httpx2.AsyncClient(trust_env=False, timeout=10) as http,
        ):
            response = await post(broker, http, INITIALIZE, **era, **headers)

        assert response.status_code == status

    asyncio.run(run())


@pytest.mark.parametrize("method", ["GET", "POST", "DELETE", "PUT"])
@pytest.mark.parametrize(
    ("headers", "status"),
    [({"Host": "evil.example"}, 421), ({"Origin": "https://evil.example"}, 403)],
)
def test_the_header_checks_come_before_any_answer_about_a_session(
    method: str, headers: dict[str, str], status: int
) -> None:
    async def run() -> None:
        async with (
            Harness().serving() as broker,
            httpx2.AsyncClient(trust_env=False, timeout=10) as http,
        ):
            known = {"Authorization": f"Bearer {ONE}", "Content-Type": "application/json"}
            known |= {"Mcp-Session-Id": "unknown", "MCP-Protocol-Version": "2025-11-25"}
            response = await http.request(method, broker.url, headers=known | headers)
            unknown = await http.request(method, broker.url, headers=headers)

        assert response.status_code == status
        # Who is asking still comes first.
        assert unknown.status_code == 401

    asyncio.run(run())


@pytest.mark.parametrize("era", [{}, MODERN], ids=["legacy", "modern"])
@pytest.mark.parametrize("level", [logging.DEBUG, logging.INFO])
def test_a_broken_request_is_not_quoted_in_the_logs(
    era: dict[str, str], level: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Where a server's log would be written. `caplog` also listens further in.
    log = io.StringIO()
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [logging.StreamHandler(log)])
    monkeypatch.setattr(root, "level", level)
    private = "Acme-Corp-made-up"
    bodies = [
        f'{{"{private}": ',
        json.dumps({"jsonrpc": "2.0", "id": {"a": private}, "method": private}),
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": private}),
        json.dumps(tool_call("request_document", description=private * 100, task="Check.")),
        json.dumps(tool_call(private)),
    ]

    async def run() -> None:
        async with (
            Harness().serving() as broker,
            httpx2.AsyncClient(trust_env=False, timeout=10) as http,
        ):
            headers = {
                "Authorization": f"Bearer {ONE}",
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "Mcp-Session-Id": private,
                **era,
            }
            sessions = [headers, headers | await handshake(broker, http)] if not era else [headers]
            for each in sessions:
                for body in bodies:
                    await http.post(broker.url, content=body, headers=each)
            await http.post(broker.url, content="{}", headers=headers | {"Origin": private})

    asyncio.run(run())

    assert "The MCP package reported a problem" in log.getvalue()
    assert private not in log.getvalue()


def test_allowed_hosts_are_a_setting() -> None:
    async def run() -> None:
        async with (
            Harness(allowed_hosts=["broker.test"]).serving() as broker,
            httpx2.AsyncClient(trust_env=False, timeout=10) as http,
        ):
            named = await post(broker, http, INITIALIZE, Host="broker.test")
            loopback = await post(broker, http, INITIALIZE)

        assert named.status_code == 200
        assert loopback.status_code == 421

    asyncio.run(run())
