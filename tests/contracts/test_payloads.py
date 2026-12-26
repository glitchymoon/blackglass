import base64
from datetime import timedelta
from uuid import uuid4

import jwt
import pytest
from pydantic import ValidationError
from tests.fakes import samples
from tests.fakes.broker import FakeBroker

from contracts import (
    MAX_DOCUMENT_BYTES,
    PLACEHOLDER_PATTERN,
    TICKET_ALGORITHM,
    IngestRequest,
    ReleaseResponse,
    SessionStatus,
    TicketClaims,
)


def test_ingest_survives_the_wire() -> None:
    sent = FakeBroker().ingest_request()

    received = IngestRequest.model_validate_json(sent.model_dump_json())

    assert received == sent
    assert received.document.decode() == samples.read("contract.txt")


@pytest.mark.parametrize("size", [0, MAX_DOCUMENT_BYTES + 1])
def test_ingest_rejects_empty_and_oversized_documents(size: int) -> None:
    body = FakeBroker().ingest_request().model_dump()
    body["document"] = base64.b64encode(b"x" * size)

    with pytest.raises(ValidationError):
        IngestRequest.model_validate(body)


def test_payloads_do_not_print_their_text() -> None:
    request = FakeBroker().ingest_request()
    released = ReleaseResponse(status=SessionStatus.APPROVED, text="fake-text")

    assert "Acme" not in repr(request)
    assert "Summarize" not in repr(request)
    assert "fake-text" not in repr(released)


@pytest.mark.parametrize("status", [s for s in SessionStatus if s is not SessionStatus.APPROVED])
def test_text_cannot_be_released_unless_approved(status: SessionStatus) -> None:
    with pytest.raises(ValidationError) as error:
        ReleaseResponse(status=status, text="fake-text")

    assert "fake-text" not in str(error.value)


def test_approved_release_must_carry_text() -> None:
    with pytest.raises(ValidationError):
        ReleaseResponse(status=SessionStatus.APPROVED)


def test_ticket_survives_signing() -> None:
    broker = FakeBroker()
    claims = broker.claims()

    payload = jwt.decode(
        broker.sign(claims), broker.ingest_request().ticket_public_key, [TICKET_ALGORITHM]
    )

    assert TicketClaims.model_validate(payload) == claims


@pytest.mark.parametrize("seconds", [-1, 0, 61])
def test_ticket_lifetime_is_limited(seconds: int) -> None:
    claims = TicketClaims.issue(session_id=uuid4(), employee_id="e", jti=uuid4())
    changed = claims.model_dump() | {"exp": claims.iat + timedelta(seconds=seconds)}

    with pytest.raises(ValidationError):
        TicketClaims.model_validate(changed)


def placeholders(name: str) -> set[str]:
    return {match.group() for match in PLACEHOLDER_PATTERN.finditer(samples.read(name))}


def test_demo_files_agree() -> None:
    assert placeholders("answer.txt") <= placeholders("approved.txt") == placeholders("masked.txt")
    assert placeholders("restored.txt") == {"[SECRET_1]"}
    for term in samples.company_terms():
        assert term.value in samples.read("contract.txt")
        assert term.value not in samples.read("masked.txt")


def test_ticket_times_are_whole_seconds() -> None:
    claims = FakeBroker().claims()
    changed = claims.model_dump() | {"exp": claims.iat + timedelta(milliseconds=500)}

    with pytest.raises(ValidationError):
        TicketClaims.model_validate(changed)
