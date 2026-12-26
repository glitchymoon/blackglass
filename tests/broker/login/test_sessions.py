"""Who gets a ticket, for which vault, and where it may show up."""

import asyncio
import logging
import re
from uuid import UUID, uuid4

import httpx2
import pytest
from tests.broker.login.standins import (
    ALICE,
    BOB,
    BROKER_TOKEN,
    PASSWORDS,
    TOKENS,
    VAULT_ORIGIN,
    Broker,
    Browser,
    employees,
    ticket_in,
)
from tests.fakes.broker import FakeBroker

from broker.interfaces import TicketSigner
from broker.login import Ed25519TicketSigner
from broker.login.pages import render, vault_origin
from vault.interfaces import TicketVerifier
from vault.tickets import create_ticket_verifier


def vault_for(broker: Broker, session_id: UUID, employee_id: str) -> TicketVerifier:
    signer: TicketSigner = broker.signer
    request = FakeBroker().ingest_request()
    return create_ticket_verifier(
        request.model_copy(
            update={
                "session_id": session_id,
                "employee_id": employee_id,
                "ticket_public_key": signer.public_key_pem,
            }
        )
    )


def test_the_employee_gets_a_ticket_their_vault_accepts(broker: Broker, browser: Browser) -> None:
    session_id = broker.sessions.put(ALICE)
    browser.log_in(ALICE)

    first = browser.get(f"/sessions/{session_id}")
    second = browser.get(f"/sessions/{session_id}")

    assert first.status_code == 200
    vault = vault_for(broker, session_id, ALICE)
    assert vault.accept(ticket_in(first.text))
    assert not vault.accept(ticket_in(first.text))
    assert vault.accept(ticket_in(second.text)), "each visit needs a fresh ticket"


def test_a_ticket_opens_no_other_vault(broker: Broker, browser: Browser) -> None:
    session_id = broker.sessions.put(ALICE)
    browser.log_in(ALICE)
    ticket = ticket_in(browser.get(f"/sessions/{session_id}").text)

    assert not vault_for(broker, broker.sessions.put(ALICE), ALICE).accept(ticket)
    assert not vault_for(broker, session_id, BOB).accept(ticket)
    assert not vault_for(Broker(), session_id, ALICE).accept(ticket)


def test_no_ticket_without_a_login(broker: Broker, browser: Browser) -> None:
    session_id = broker.sessions.put(ALICE)

    response = browser.get(f"/sessions/{session_id}")

    assert response.status_code == 303
    assert response.headers["location"] == f"/login?next=/sessions/{session_id}"
    assert response.headers["cache-control"] == "no-store"
    assert "ticket" not in response.text
    # Nor does the redirect tell whether the session exists.
    assert browser.get(f"/sessions/{uuid4()}").text == response.text


def test_no_ticket_after_the_login_ends(broker: Broker, browser: Browser) -> None:
    path = f"/sessions/{broker.sessions.put(ALICE)}"
    browser.log_in(ALICE)
    assert browser.get(path).status_code == 200

    broker.clock.now += 8 * 60 * 60

    assert browser.get(path).status_code == 303


def test_someone_else_s_session_looks_like_a_missing_one(broker: Broker, browser: Browser) -> None:
    hers = broker.sessions.put(ALICE)
    her_receipt = broker.receipts.put(ALICE)
    her_ending_session = broker.sessions.put(ALICE)
    broker.receipts.put(ALICE, her_ending_session)
    missing = uuid4()
    browser.log_in(BOB)

    answers = [
        browser.get(f"/sessions/{identifier}")
        for identifier in (missing, hers, her_receipt, her_ending_session, "not-an-id")
    ]

    def visible(response: httpx2.Response) -> tuple[int, str, dict[str, str]]:
        return response.status_code, response.text, dict(response.headers)

    assert answers[0].status_code == 404
    assert all(visible(answer) == visible(answers[0]) for answer in answers)
    # The same work for each, so that timing does not tell them apart either.
    assert broker.receipts.reads == [missing, hers, her_receipt, her_ending_session]


def test_a_finished_session_leads_its_employee_to_the_receipt(
    broker: Broker, browser: Browser
) -> None:
    session_id = broker.receipts.put(ALICE)
    browser.log_in(ALICE)

    response = browser.get(f"/sessions/{session_id}")

    assert response.status_code == 303
    assert response.headers["location"] == f"/receipts/{session_id}"


def test_a_session_that_is_ending_still_opens_its_vault(broker: Broker, browser: Browser) -> None:
    session_id = broker.sessions.put(ALICE)
    broker.receipts.put(ALICE, session_id)
    browser.log_in(ALICE)

    assert browser.get(f"/sessions/{session_id}").status_code == 200


def test_the_ticket_page_can_post_to_that_vault_only(broker: Broker, browser: Browser) -> None:
    session_id = broker.sessions.put(ALICE, f"{VAULT_ORIGIN}/")
    browser.log_in(ALICE)

    response = browser.get(f"/sessions/{session_id}")

    assert response.headers["content-security-policy"] == (
        "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; "
        f"form-action {VAULT_ORIGIN}; base-uri 'none'; frame-ancestors 'none'"
    )
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert f'method="post" action="{VAULT_ORIGIN}/enter"' in response.text
    assert "<button>Open the review</button>" in response.text
    # The policy blocks inline script, so submitting has to come from the served file.
    assert re.findall(r"<script.*", response.text) == [
        '<script src="/login/assets/enter.js" defer></script>'
    ]
    assert browser.get("/login/assets/enter.js").status_code == 200
    assert BROKER_TOKEN not in response.text


@pytest.mark.parametrize(
    "address",
    ["https://vault.example", "https://vault.example:8443", "https://http--a--b.example"],
)
def test_accepts_a_plain_https_address(address: str) -> None:
    assert vault_origin(address) == address
    assert vault_origin(f"{address}/") == address


@pytest.mark.parametrize(
    "address",
    [
        "",
        "vault.example",
        "http://vault.example",
        "https://",
        "https://vault.example/path",
        "https://vault.example//",
        "https://vault.example?a",
        "https://vault.example#a",
        "https://user@vault.example",
        "https://vault.example:port",
        "https://vault.example; script-src *",
        "https://vault.example https://evil.example",
        "https://*.example",
        "https://vault.example\n",
        "https://vault.example\r\nSet-Cookie: a=b",
        'https://vault.example"><script>',
        "https://v\u00e4ult.example",
        "javascript:alert(1)",
    ],
)
def test_refuses_any_other_address_without_repeating_it(address: str) -> None:
    with pytest.raises(ValueError, match=r"^the vault's address is not an HTTPS origin$"):
        vault_origin(address)


def test_a_bad_vault_address_gets_no_ticket(broker: Broker, browser: Browser) -> None:
    session_id = broker.sessions.put(ALICE, "https://vault.example; script-src *")
    browser.log_in(ALICE)

    with pytest.raises(ValueError, match="not an HTTPS origin"):
        browser.get(f"/sessions/{session_id}")


def test_pages_escape_what_they_show() -> None:
    page = render("signed_in.html", employee_id="<script>alert(1)</script>").body

    assert b"<script" not in page


def test_each_signer_has_its_own_key_and_hides_it() -> None:
    signer = Ed25519TicketSigner()

    assert signer.public_key_pem.startswith("-----BEGIN PUBLIC KEY-----")
    assert signer.public_key_pem == signer.public_key_pem
    assert signer.public_key_pem != Ed25519TicketSigner().public_key_pem


def test_secrets_stay_out_of_logs_errors_and_urls(
    broker: Broker, browser: Browser, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    session_id = broker.sessions.put(ALICE)
    seen: list[httpx2.Response] = [
        browser.get(f"/sessions/{session_id}"),
        browser.try_password(ALICE, "wrong-" + PASSWORDS[ALICE], next=f"/sessions/{session_id}"),
        browser.try_password(ALICE, PASSWORDS[ALICE] * 20),
        browser.post("/login", "cross-site", employee_id=ALICE, password=PASSWORDS[ALICE]),
        browser.log_in(ALICE),
        browser.get("/login", Authorization=f"Bearer {TOKENS[ALICE]}"),
    ]
    page = browser.get(f"/sessions/{session_id}")
    broker.login.employee_for_mcp_token(TOKENS[ALICE])
    ticket = ticket_in(page.text)
    cookies = list(browser.client.cookies.values())
    assert len(cookies) == 2

    urls = [f"{r.request.url} {r.headers.get('location', '')}" for r in [*seen, page]]
    public = "\n".join([caplog.text, *urls, *(response.text for response in seen)])
    for secret in (PASSWORDS[ALICE], TOKENS[ALICE], BROKER_TOKEN, ticket, *cookies):
        assert secret not in public
    signature = ticket.rsplit(".", 1)[1]
    assert signature not in public + str(page.headers)


def test_objects_do_not_print_their_secrets() -> None:
    broker = Broker()
    signed_in = asyncio.run(
        broker.login.sign_in(ALICE, PASSWORDS[ALICE], known_browser="", address="")
    )
    assert signed_in is not None

    printed = repr((signed_in, employees(), broker.login, broker.signer))

    alice = employees()[0]
    for secret in (
        signed_in.session,
        signed_in.known_browser,
        alice.password_hash,
        alice.mcp_token_hash,
    ):
        assert secret not in printed
