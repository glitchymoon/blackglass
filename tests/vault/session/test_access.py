"""Who may call what, what every response carries, and what must never appear in one."""

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import cast
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.types import Message, Receive, Scope, Send
from tests.fakes import samples
from tests.fakes.broker import FakeBroker
from tests.vault.session.conftest import Vault
from tests.vault.session.standins import BROKER, TOKEN, ticket_form
from uvicorn._types import WWWScope
from uvicorn.protocols.utils import get_path_with_query_string

from contracts import ReleaseResponse, SessionStatus
from vault.session import SessionSettings
from vault.session.responses import PAGE_POLICY, SealedResponses

S = SessionStatus
COOKIE = "__Host-review"
FORMS = ["/review/approve", "/review/reject", "/review/finish", "/review/drill"]
BROKER_CALLS = [("POST", "/ingest"), ("GET", "/release"), ("POST", "/answer"), ("GET", "/receipt")]
MARKER = "marker-7f3a"


def fail() -> None:
    raise ValueError(MARKER) from KeyError(MARKER)


def fail_with_http_error() -> None:
    # FastAPI would send this detail to the caller.
    raise HTTPException(418, detail=MARKER)


# Settings


@pytest.mark.parametrize("token", [None, "", "x" * 31])
def test_refuses_to_start_without_a_long_token(
    monkeypatch: pytest.MonkeyPatch, token: str | None
) -> None:
    monkeypatch.delenv("VAULT_BROKER_TOKEN", raising=False)
    if token is not None:
        monkeypatch.setenv("VAULT_BROKER_TOKEN", token)

    with pytest.raises(ValidationError) as error:
        SessionSettings.model_validate({})

    assert not token or token not in str(error.value)


def test_reads_the_token_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VAULT_BROKER_TOKEN", "x" * 32)

    settings = SessionSettings.model_validate({})

    assert settings.broker_token.get_secret_value() == "x" * 32
    assert "x" * 32 not in repr(settings)


# Tickets


def test_entering_sets_a_locked_down_cookie(vault: Vault) -> None:
    vault.ingest()

    response = vault.client.post("/enter", data=ticket_form(vault.broker))

    assert (response.status_code, response.headers["location"]) == (303, "/review")
    name_and_value, *attributes = response.headers["set-cookie"].split("; ")
    assert name_and_value.startswith(f"{COOKIE}=")
    assert len(name_and_value) > len(COOKIE) + 40
    assert {a.lower() for a in attributes} == {"httponly", "secure", "samesite=lax", "path=/"}


def test_each_entry_gets_its_own_cookie_and_csrf_token(vault: Vault) -> None:
    vault.ingest()
    first = vault.enter()
    first_cookie = vault.client.cookies[COOKIE]
    second = vault.enter()

    assert vault.client.cookies[COOKIE] != first_cookie
    assert first.csrf != second.csrf
    # The browser now holds the second cookie, which the first token does not belong to.
    response = vault.client.post("/review/drill", data={"csrf": first.csrf})
    assert response.status_code == 403


def test_bad_tickets_are_refused(vault: Vault) -> None:
    vault.ingest()
    claims = vault.broker.claims()
    used = vault.broker.sign(claims)
    assert vault.client.post("/enter", data={"ticket": used}).status_code == 303
    vault.client.cookies.clear()
    wrong = [
        used,
        FakeBroker().sign(vault.broker.claims()),
        vault.broker.sign(claims.model_copy(update={"session_id": uuid4(), "jti": uuid4()})),
        "",
        "not a ticket",
        "\x00\U0001f600",
        "a.b.c" * 10_000,
    ]

    for ticket in wrong:
        response = vault.client.post("/enter", data={"ticket": ticket})
        assert response.status_code == 403
        assert "set-cookie" not in response.headers


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("application/x-www-form-urlencoded", b""),
        ("application/x-www-form-urlencoded", b"ticket=%ff%00%ED%A0%80&&=&ticket"),
        ("application/json", b'{"ticket": "marker-7f3a"}'),
        ("multipart/form-data", b"marker-7f3a"),
        ("multipart/form-data; boundary=x", b"marker-7f3a"),
        (
            "multipart/form-data; boundary=x",
            b'--x\r\nContent-Disposition: form-data; name="ticket"; filename="marker-7f3a"\r\n'
            b"\r\nmarker-7f3a\r\n--x--\r\n",
        ),
        ("marker-7f3a", b"\x00\xff"),
    ],
)
def test_entering_tolerates_garbage(
    vault: Vault, caplog: pytest.LogCaptureFixture, content_type: str, body: bytes
) -> None:
    vault.ingest()

    response = vault.client.post("/enter", content=body, headers={"Content-Type": content_type})

    assert response.status_code in {400, 403, 422}
    assert MARKER not in response.text + caplog.text


def test_nobody_can_enter_an_empty_vault(vault: Vault) -> None:
    response = vault.client.post("/enter", data=ticket_form(vault.broker))

    assert response.status_code == 403


def test_one_ticket_used_many_times_at_once_enters_once(vault: Vault) -> None:
    vault.ingest()
    form = ticket_form(vault.broker)

    def enter() -> int:
        return vault.client.post("/enter", data=form).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        entries = [pool.submit(enter) for _ in range(8)]
        codes = [entry.result() for entry in entries]

    assert sorted(codes) == [303] + [403] * 7


# Cookies, tokens and the broker


@pytest.mark.parametrize("cookie", [None, "", "wrong", "w\u00f6rong"])
def test_every_page_needs_the_cookie(vault: Vault, cookie: str | None) -> None:
    csrf = vault.reach(S.IN_REVIEW).csrf
    before = vault.release()
    vault.client.cookies.clear()
    headers = {} if cookie is None else {b"Cookie": f"{COOKIE}={cookie}".encode()}

    assert vault.client.get("/review", headers=headers).status_code == 403
    for path in FORMS:
        # Without `text`, so that the cookie is seen to be checked before the form.
        response = vault.client.post(path, data={"csrf": csrf}, headers=headers)
        assert response.status_code == 403

    assert vault.release() == before


@pytest.mark.parametrize("csrf", [None, "", "wrong", "w\u00f6rong"])
@pytest.mark.parametrize("path", FORMS)
def test_every_form_needs_the_csrf_token(vault: Vault, path: str, csrf: str | None) -> None:
    vault.reach(S.IN_REVIEW)
    form = {"text": "fine"} if csrf is None else {"text": "fine", "csrf": csrf}

    assert vault.client.post(path, data=form).status_code == 403

    assert vault.release().status is S.IN_REVIEW
    assert vault.client.get("/receipt", headers=BROKER).json()["drill_blocked"] is None


def test_approval_needs_a_text(vault: Vault) -> None:
    employee = vault.reach(S.IN_REVIEW)

    assert employee.post("approve")[0] == 422

    assert vault.release().status is S.IN_REVIEW


def test_the_broker_token_opens_no_pages(vault: Vault) -> None:
    vault.reach(S.IN_REVIEW)
    vault.client.cookies.clear()

    assert vault.client.get("/review", headers=BROKER).status_code == 403
    for path in FORMS:
        response = vault.client.post(path, headers=BROKER, data={"csrf": TOKEN, "text": "fine"})
        assert response.status_code == 403


@pytest.mark.parametrize(("method", "path"), BROKER_CALLS)
def test_the_cookie_opens_no_broker_calls(vault: Vault, method: str, path: str) -> None:
    vault.reach(S.APPROVED)
    cookie = vault.client.cookies[COOKIE]

    assert vault.client.request(method, path).status_code == 401
    headers = {"Authorization": f"Bearer {cookie}"}
    assert vault.client.request(method, path, headers=headers).status_code == 401
    assert vault.release().status is S.APPROVED


# What responses and logs carry


def test_every_response_is_sealed(vault: Vault) -> None:
    client = vault.client
    empty = [client.get("/receipt", headers=BROKER), client.get("/release", headers=BROKER)]
    employee = vault.reach(S.IN_REVIEW)
    form = {"csrf": employee.csrf, "text": "Signed by John Smith"}
    responses = [
        *empty,
        client.get("/release"),
        client.get("/receipt", headers=BROKER),
        client.post("/ingest", json={}, headers=BROKER),
        client.post("/ingest", content=b"{", headers=BROKER),
        client.post("/enter"),
        client.post("/enter", data=ticket_form(vault.broker)),
        client.get("/review"),
        client.post("/review/approve", data=form),
        client.get("/nowhere"),
        client.get("/enter"),
        client.post("/enter", content=b"x" * 11_000_000),
    ]
    vault.renderer.before = fail
    responses.append(client.get("/review"))

    assert {r.status_code for r in responses} == {
        200, 303, 401, 403, 404, 405, 409, 413, 422, 500,
    }  # fmt: skip
    for response in responses:
        assert response.headers.get_list("cache-control") == ["no-store"]
        assert response.headers.get_list("content-security-policy") == [PAGE_POLICY]
    assert responses[8].headers["content-type"].startswith("text/html")


def test_the_page_policy_is_the_one_in_the_contract() -> None:
    contract = (samples.DEMO.parent / "docs" / "contract.md").read_text(encoding="utf-8")

    assert f"`Content-Security-Policy: {PAGE_POLICY}`" in contract


@pytest.mark.parametrize("part", ["mask", "find_leaks", "restore", "render", "drill"])
def test_an_error_never_carries_document_text(
    vault: Vault, caplog: pytest.LogCaptureFixture, part: str
) -> None:
    caplog.set_level(logging.DEBUG)
    vault.engine.before[part] = fail
    if part == "mask":
        vault.ingest()
        vault.wait_until(S.FAILED)
        assert "Could not prepare the document: ValueError" in caplog.text
    else:
        employee = vault.reach(S.APPROVED if part == "restore" else S.IN_REVIEW)
        if part == "render":
            vault.renderer.before = fail
        if part == "drill":
            vault.drill.during = fail
        response = {
            "find_leaks": lambda: employee.post("approve", text="fine"),
            "restore": lambda: (vault.answer(), ""),
            "render": lambda: employee.post("reject"),
            "drill": lambda: employee.post("drill"),
        }[part]()
        assert response[0] == 500
        assert MARKER not in response[1]
        assert "failed: ValueError" in caplog.text

    assert MARKER not in caplog.text


@pytest.mark.parametrize("part", ["find_leaks", "restore", "render"])
def test_an_http_error_from_a_part_is_not_passed_on(vault: Vault, part: str) -> None:
    employee = vault.reach(S.APPROVED if part == "restore" else S.IN_REVIEW)
    vault.engine.before[part] = fail_with_http_error
    if part == "restore":
        response = vault.client.post("/answer", json={"answer": "fine"}, headers=BROKER)
        outcome = response.status_code, response.text
    elif part == "render":
        vault.renderer.before = fail_with_http_error
        outcome = employee.post("reject")
    else:
        outcome = employee.post("approve", text="fine")

    assert outcome == (500, '{"detail":"Internal Server Error"}')


def test_a_full_session_logs_no_text(vault: Vault, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    employee = vault.reach(S.IN_REVIEW)
    employee.post("approve", text="Signed by John Smith")
    employee.post("approve", text=samples.read("approved.txt"))
    vault.answer()
    employee.page()
    employee.post("finish")

    assert vault.release() == ReleaseResponse(status=S.CLOSED)
    for text in ["John", "Acme", "sample-winter-lamp", "COMPANY_1", employee.csrf, TOKEN]:
        assert text not in caplog.text


def test_an_error_after_the_response_started_stays_quiet(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sent: list[Message] = []

    async def app(_scope: Scope, _receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise ValueError(MARKER)

    async def receive() -> Message:
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    asyncio.run(SealedResponses(app)({"type": "http"}, receive, send))

    assert [message["type"] for message in sent] == ["http.response.start"]
    assert MARKER not in caplog.text


@pytest.mark.parametrize("path", ["/enter", "/review", "/nowhere"])
def test_a_ticket_in_the_url_is_not_logged(vault: Vault, path: str) -> None:
    logged: list[str] = []

    async def server(scope: Scope, receive: Receive, send: Send) -> None:
        async def log_then_send(message: Message) -> None:
            # Uvicorn writes its access log line from the scope at this moment.
            if message["type"] == "http.response.start":
                logged.append(get_path_with_query_string(cast(WWWScope, scope)))
            await send(message)

        await vault.app(scope, receive, log_then_send)

    TestClient(server).get(f"{path}?ticket={MARKER}")

    assert logged == [path]
