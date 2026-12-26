"""Rules every vault must follow. Add the real vault to `vault` so both stay in step."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from contracts import AnswerRequest, ReleaseResponse, SessionStatus
from tests.fakes import samples
from tests.fakes.broker import FakeBroker
from tests.fakes.vault import FakeVault

TOKEN = "fake-broker-token"  # noqa: S105
CALLS = [("POST", "/ingest"), ("GET", "/release"), ("POST", "/answer")]


@dataclass
class VaultUnderTest:
    client: TestClient
    approve: Callable[[], None]

    def ingest(self) -> int:
        body = FakeBroker().ingest_request().model_dump_json()
        return self.client.post("/ingest", content=body).status_code

    def release(self) -> ReleaseResponse:
        response = self.client.get("/release")
        assert response.status_code == 200
        return ReleaseResponse.model_validate_json(response.content)

    def answer(self) -> int:
        body = AnswerRequest(answer=samples.read("answer.txt")).model_dump_json()
        return self.client.post("/answer", content=body).status_code


@pytest.fixture(params=["fake"])
def vault() -> Iterator[VaultUnderTest]:
    fake = FakeVault(TOKEN)
    headers = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}
    with TestClient(fake.app, headers=headers) as client:
        yield VaultUnderTest(client, fake.approve)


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


def test_releases_nothing_before_approval(vault: VaultUnderTest) -> None:
    assert vault.release().text is None
    vault.ingest()

    release = vault.release()

    assert release.status in {SessionStatus.PREPARING, SessionStatus.IN_REVIEW}
    assert release.text is None


def test_takes_no_answer_before_approval(vault: VaultUnderTest) -> None:
    vault.ingest()

    assert vault.answer() == 409


def test_releases_exactly_the_approved_text(vault: VaultUnderTest) -> None:
    vault.ingest()
    vault.approve()

    assert vault.release().text == samples.read("approved.txt")


def test_takes_one_answer_then_stops_releasing(vault: VaultUnderTest) -> None:
    vault.ingest()
    vault.approve()

    assert vault.answer() == 204
    assert vault.answer() == 409
    assert vault.release() == ReleaseResponse(status=SessionStatus.ANSWERED)
