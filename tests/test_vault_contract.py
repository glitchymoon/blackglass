"""Rules every vault must follow. Add the real vault to `vault` so both stay in step.

For the real vault, `approve` and `finish` sign a ticket with `broker`, enter, and post the form.
Give it the same `clock` and a stand-in `ClueFinder`, so that no test waits or needs a model.
"""

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from contracts import AnswerRequest, Receipt, ReleaseResponse, SessionStatus, ValueKind
from tests.fakes import samples
from tests.fakes.broker import FakeBroker
from tests.fakes.vault import FakeVault
from tests.vault.session.standins import DemoEngine, Employee, create_vault_app, open_client

TOKEN = "fake-broker-token-of-32-characters"  # noqa: S105
CALLS = [("POST", "/ingest"), ("GET", "/release"), ("POST", "/answer"), ("GET", "/receipt")]


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@dataclass
class VaultUnderTest:
    client: TestClient
    clock: Clock
    approve: Callable[[str], None]
    finish: Callable[[], None]
    broker: FakeBroker = field(default_factory=FakeBroker)

    def ingest(self, **changes: Any) -> int:
        body = self.broker.ingest_request().model_dump(mode="json") | changes
        return self.client.post("/ingest", json=body).status_code

    def release(self) -> ReleaseResponse:
        response = self.client.get("/release")
        assert response.status_code == 200
        return ReleaseResponse.model_validate_json(response.content)

    def receipt(self) -> Receipt:
        response = self.client.get("/receipt")
        assert response.status_code == 200
        return Receipt.model_validate_json(response.content)

    def answer(self) -> int:
        body = AnswerRequest(answer=samples.read("answer.txt"))
        return self.client.post("/answer", json=body.model_dump(mode="json")).status_code

    def start_review(self) -> None:
        assert self.ingest() == 202
        deadline = time.monotonic() + 5
        while self.release().status is SessionStatus.PREPARING:
            assert time.monotonic() < deadline, "the vault never became ready for review"
            time.sleep(0.01)
        assert self.release().status is SessionStatus.IN_REVIEW


@pytest.fixture(params=["fake", "real"])
def vault(request: pytest.FixtureRequest) -> Iterator[VaultUnderTest]:
    clock = Clock()
    if request.param == "fake":
        fake = FakeVault(TOKEN, clock)
        with TestClient(fake.app, headers={"Authorization": f"Bearer {TOKEN}"}) as client:
            yield VaultUnderTest(client, clock, fake.approve, fake.finish)
        return

    # Replace DemoEngine with the engine of part 1 once it is merged.
    app = create_vault_app(token=TOKEN, clock=clock, engine=DemoEngine())
    with open_client(app) as client:
        client.headers["Authorization"] = f"Bearer {TOKEN}"
        broker = FakeBroker()

        def approve(text: str) -> None:
            assert Employee(client, broker).post("approve", text=text)[0] in {303, 422}

        def finish() -> None:
            assert Employee(client, broker).post("finish")[0] == 200

        yield VaultUnderTest(client, clock, approve, finish, broker)


@pytest.mark.parametrize(("method", "path"), CALLS)
@pytest.mark.parametrize("authorization", ["", "Bearer wrong", "Bearer w\u00f6rong"])
def test_only_the_broker_may_call(
    vault: VaultUnderTest, method: str, path: str, authorization: str
) -> None:
    headers = {b"Authorization": authorization.encode()}

    assert vault.client.request(method, path, headers=headers).status_code == 401


def test_holds_one_document_only(vault: VaultUnderTest) -> None:
    assert vault.ingest() == 202
    assert vault.ingest() == 409


@pytest.mark.parametrize(
    "changes",
    [
        {"document": "not base64!"},
        {"document": "/w=="},  # one byte, 0xFF, which is not UTF-8
        {"ticket_public_key": "not a key"},
    ],
)
def test_unusable_documents_leave_the_vault_empty(
    vault: VaultUnderTest, changes: dict[str, str]
) -> None:
    assert vault.ingest(**changes) == 422
    assert vault.ingest() == 202


@pytest.mark.parametrize(("document", "expected"), [("not base64!", 422), ("/w==", 409)])
def test_a_full_vault_checks_shape_then_state_then_content(
    vault: VaultUnderTest, document: str, expected: int
) -> None:
    vault.ingest()

    assert vault.ingest(document=document) == expected


def test_rejected_input_is_not_repeated(vault: VaultUnderTest) -> None:
    response = vault.client.post("/ingest", json={"fake-field": "fake-text"})

    assert response.status_code == 422
    assert "fake-" not in response.text


def test_releases_nothing_before_approval(vault: VaultUnderTest) -> None:
    assert vault.release() == ReleaseResponse(status=SessionStatus.PREPARING)
    vault.start_review()

    assert vault.release() == ReleaseResponse(status=SessionStatus.IN_REVIEW)


def test_takes_no_answer_before_approval(vault: VaultUnderTest) -> None:
    vault.start_review()

    assert vault.answer() == 409


def test_releases_exactly_what_the_employee_approved(vault: VaultUnderTest) -> None:
    vault.start_review()
    edited = samples.read("approved.txt") + "\nOne line the employee added.\n"

    # Browsers submit text boxes with CRLF line endings.
    vault.approve(edited.replace("\n", "\r\n"))

    assert vault.release() == ReleaseResponse(status=SessionStatus.APPROVED, text=edited)


@pytest.mark.parametrize(
    "leak",
    [
        "Signed by John Smith",
        "JOHN\r\nSMITH",
        "(acme  corp)",
        "xsample-winter-lampx",
        "Contact John.Smith@acme.example.",
        "Call +44 113 496 0123.",
        "The fee is $50,000.",
    ],
)
def test_a_leak_blocks_approval(vault: VaultUnderTest, leak: str) -> None:
    vault.start_review()

    vault.approve(samples.read("approved.txt") + leak)

    assert vault.release() == ReleaseResponse(status=SessionStatus.IN_REVIEW)


def test_takes_one_answer_then_stops_releasing(vault: VaultUnderTest) -> None:
    vault.start_review()
    vault.approve(samples.read("approved.txt"))

    assert vault.answer() == 204
    assert vault.answer() == 409
    assert vault.release() == ReleaseResponse(status=SessionStatus.ANSWERED)


def test_has_no_receipt_before_a_document(vault: VaultUnderTest) -> None:
    assert vault.client.get("/receipt").status_code == 409


def test_receipt_counts_what_happened(vault: VaultUnderTest) -> None:
    vault.start_review()
    vault.approve("Signed by John Smith")
    blocked = vault.receipt()
    vault.approve(samples.read("approved.txt"))
    approved = vault.receipt()

    assert (blocked.approvals_blocked, blocked.approved_at) == (1, None)
    assert approved.approvals_blocked == 1
    assert approved.approved_at is not None
    assert approved.status is SessionStatus.APPROVED
    assert (approved.session_id, approved.employee_id) == (
        vault.broker.session_id,
        vault.broker.employee_id,
    )
    assert approved.hidden_values == {
        ValueKind.COMPANY: 2,
        ValueKind.PERSON: 1,
        ValueKind.AMOUNT: 3,
        ValueKind.EMAIL: 1,
        ValueKind.PHONE: 1,
        ValueKind.SECRET: 1,
    }


def test_a_name_inside_a_longer_word_is_not_a_leak(vault: VaultUnderTest) -> None:
    vault.start_review()

    vault.approve("Acme Corporate-style wording")

    assert vault.release().status is SessionStatus.APPROVED


def test_an_idle_vault_stops_releasing_on_time(vault: VaultUnderTest) -> None:
    vault.start_review()
    vault.approve(samples.read("approved.txt"))

    vault.clock.now += timedelta(minutes=30)

    assert vault.release() == ReleaseResponse(status=SessionStatus.EXPIRED)
    assert vault.answer() == 409


def test_an_expired_vault_takes_no_document(vault: VaultUnderTest) -> None:
    vault.clock.now += timedelta(minutes=30)

    assert vault.ingest() == 409


def test_receipt_survives_closing(vault: VaultUnderTest) -> None:
    vault.start_review()
    vault.approve(samples.read("approved.txt"))
    vault.answer()
    before = vault.receipt()

    vault.finish()

    assert vault.receipt() == before.model_copy(update={"status": SessionStatus.CLOSED})
