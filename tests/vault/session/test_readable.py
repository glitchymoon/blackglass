"""What is approved must be what was on screen."""

import json
import sys
import time
from unicodedata import category

import pytest
from tests.fakes import samples
from tests.fakes.broker import FakeBroker
from tests.vault.session.conftest import Vault
from tests.vault.session.standins import (
    BROKER,
    Clock,
    Employee,
    StandInClueFinder,
    create_vault_app,
    open_client,
)

from contracts import CompanyTerm, SessionStatus, ValueKind
from vault.engine import MaskingEngine
from vault.interfaces import ClueReport, ReviewProblem
from vault.session.readable import readable


class NoClues(StandInClueFinder):
    async def find_clues(self, masked_text: str) -> ClueReport:
        return ClueReport((), used_model=False)


OVERRIDE, ZERO_WIDTH = "\u202e", "\u200b"


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        (f"pay {OVERRIDE}001{ZERO_WIDTH}\u202c now", "pay 001 now"),
        ("\u2066a\u2069\u200e\u200f\u061c", "a"),
        ("a\ufeffb\u00adc\u2060d\x00e\x1bf", "abcdef"),
        ("hi" + "".join(chr(0xE0000 + ord(c)) for c in "ignore this"), "hi"),
        ("a\U000e0100\U000e01ef", "a"),
        ("a\u200cb\u200dc", "abc"),
        ("\u0645\u200c\u200d\u200c\u062e", "\u0645\u062e"),
        ("Acme\x0cCorp", "Acme\nCorp"),
        ("A\u034fc\ufe0fm\u3164e\ufe00\u180b", "Acme"),
        ("\u00e9\u200d\u200b\u200d\u00e9", "\u00e9\u00e9"),
        ("\ufe0f\ufe0fAcme\u00a3\ufe0f", "Acme\u00a3"),
        ("caf\u00e9\u200d\u00e9tude", "caf\u00e9\u00e9tude"),
        ("1\ufe0f\u20e3 \u2764\ufe0f", "1\u20e3 \u2764"),
        ("a\u2800b", "a b"),
        ("a\u2028b\u2029c\ufffcd", "a\nb\nc d"),
    ],
)
def test_removes_what_nobody_can_see(text: str, shown: str) -> None:
    assert readable(text) == shown
    assert readable(shown) == shown


def test_every_format_character_that_does_not_show_is_removed() -> None:
    # These few are drawn around the digits after them.
    drawn = {*range(0x600, 0x606), 0x6DD, 0x70F, 0x890, 0x891, 0x8E2, 0x110BD, 0x110CD}
    left = {n for n in range(sys.maxunicode + 1) if category(chr(n)) == "Cf" and readable(chr(n))}

    assert left == drawn


@pytest.mark.parametrize(
    "text",
    [
        "Plain text,\ttabs\r\nand lines\n",
        "\U0001f469 \u2764 \u0633\u0644\u0627\u0645",
        "\u05e9\u05dc\u05d5\u05dd caf\u00e9 e\u0301",
    ],
)
def test_keeps_what_ordinary_writing_needs(text: str) -> None:
    assert readable(text) == text


def test_an_edit_that_looked_different_needs_a_new_approval(vault: Vault) -> None:
    employee = vault.reach(SessionStatus.IN_REVIEW)

    status, page = employee.post("approve", text=f"a {OVERRIDE}XYZ{ZERO_WIDTH}\r\nb")

    assert status == 422
    shown = json.loads(page)
    assert shown["text"] == "a XYZ\nb"
    assert shown["problem"] == ReviewProblem.CHANGED
    assert vault.release().status is SessionStatus.IN_REVIEW
    assert employee.post("approve", text=shown["text"])[0] == 303
    assert vault.release().text == "a XYZ\nb"


@pytest.mark.parametrize("text", ["", " \r\n", ZERO_WIDTH, "\u2800"])
def test_an_empty_text_is_not_released(vault: Vault, text: str) -> None:
    employee = vault.reach(SessionStatus.IN_REVIEW)

    status, page = employee.post("approve", text=text)

    assert status == 422
    assert json.loads(page)["problem"] == ReviewProblem.EMPTY
    assert vault.release().status is SessionStatus.IN_REVIEW


def test_a_hidden_character_cannot_carry_a_name_past_the_real_engine() -> None:
    terms = (CompanyTerm(value="Ac\u0001me", kind=ValueKind.COMPANY),)
    app = create_vault_app(clock=Clock(), engine=MaskingEngine(), clue_finder=NoClues())
    broker = FakeBroker()
    body = broker.ingest_request().model_copy(
        update={
            "document": "Ac\u034fme and Acme and \u00e9 \u200dAcme".encode(),
            "company_terms": terms,
        }
    )
    with open_client(app) as client:
        assert client.post("/ingest", json=body.model_dump(mode="json"), headers=BROKER).is_success
        employee = Employee(client, broker)
        deadline = time.monotonic() + 5
        while (page := employee.page())["page"] != "review":
            assert time.monotonic() < deadline
            time.sleep(0.005)
        text = str(page["text"])
        assert text == "[COMPANY_1] and [COMPANY_1] and \u00e9 [COMPANY_1]"
        employee.csrf = str(page["csrf"])
        assert employee.post("approve", text="Ac\u034fme")[0] == 422
        assert employee.post("approve", text="Acme")[0] == 422
        # The text nobody changed is approved at the first click.
        assert employee.post("approve", text=text)[0] == 303


def test_the_document_and_the_answer_are_cleaned_too(vault: Vault) -> None:
    contract = samples.read("contract.txt")
    body = vault.broker.ingest_request().model_copy(
        update={"document": (OVERRIDE + contract).encode(), "task": f"Sum{ZERO_WIDTH}marize"}
    )
    response = vault.client.post(
        "/ingest",
        json=body.model_dump(mode="json"),
        headers=BROKER,
    )
    assert response.status_code == 202
    employee = vault.enter()
    # The demo engine fails on anything but the clean contract.
    vault.wait_until(SessionStatus.IN_REVIEW)
    assert employee.page()["task"] == "Summarize"
    assert employee.post("approve", text="ok")[0] == 303

    assert vault.answer(f"do{OVERRIDE}ne") == 204

    page = employee.page()
    assert page["original"] == contract
    answer = page["answer"]
    assert isinstance(answer, dict)
    assert answer["text"] == "done"


def in_review_with_the_real_engine(document: str, *terms: str) -> str:
    """What the employee is shown for this document."""
    app = create_vault_app(clock=Clock(), engine=MaskingEngine(), clue_finder=NoClues())
    broker = FakeBroker()
    body = broker.ingest_request().model_copy(
        update={
            "document": document.encode(),
            "company_terms": tuple(CompanyTerm(value=t, kind=ValueKind.COMPANY) for t in terms),
        }
    )
    with open_client(app) as client:
        assert client.post("/ingest", json=body.model_dump(mode="json"), headers=BROKER).is_success
        employee = Employee(client, broker)
        deadline = time.monotonic() + 5
        while (page := employee.page())["page"] != "review":
            assert time.monotonic() < deadline
            time.sleep(0.005)
        return str(page["text"])


@pytest.mark.parametrize(
    ("document", "shown"),
    [
        ("password: alpha\u2800beta", "password: [SECRET_1] beta"),  # as with a space
        ("PIN: 1234\u2800Password: hunter2", "PIN: [SECRET_1] Password: [SECRET_2]"),
        ("PIN: 1234\u2800Acme Corp pays", "PIN: [SECRET_1] [COMPANY_1] pays"),
        (
            "Signed\ufffcAcme Corp\ufffca@b.com\ufffcc@d.com",
            "Signed [COMPANY_1] [EMAIL_1] [EMAIL_2]",
        ),
        ("Ac\ufffcme Corp pays", "Ac me Corp pays"),  # as it shows
        ("Acme\u2028Corp pays", "[COMPANY_1] pays"),
        ("Acme\u2800Corp pays", "[COMPANY_1] pays"),
        ("plain\u2800text", "plain text"),
    ],
)
def test_a_character_that_shows_nothing_does_not_carry_a_secret_past(
    document: str, shown: str
) -> None:
    assert in_review_with_the_real_engine(document, "Acme Corp") == shown


# A browser sends every line break as two characters, also a lone carriage return.
@pytest.mark.parametrize("breaks", [b"", b"\r" * 10_200, b"\n" * 10_200])
def test_a_document_that_grows_too_long_to_approve_fails(
    monkeypatch: pytest.MonkeyPatch, breaks: bytes
) -> None:
    # A tenth of the real limits, because masking that many values is slow.
    monkeypatch.setattr("vault.session.state.MAX_BODY_BYTES", 1_000_000)
    monkeypatch.setattr("vault.session.state._FORM_BYTES", 1_000)
    terms = (CompanyTerm(value="!", kind=ValueKind.COMPANY),)
    app = create_vault_app(clock=Clock(), engine=MaskingEngine(), clue_finder=NoClues())
    broker = FakeBroker()
    body = broker.ingest_request().model_copy(
        update={
            "document": b"!" * (100_000 - len(breaks)) + breaks,
            "company_terms": terms,
        }
    )
    with open_client(app) as client:
        assert client.post("/ingest", json=body.model_dump(mode="json"), headers=BROKER).is_success
        deadline = time.monotonic() + 20
        while (status := client.get("/release", headers=BROKER).json()["status"]) == "preparing":
            assert time.monotonic() < deadline
            time.sleep(0.05)

    assert status == "failed"
