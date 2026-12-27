"""Stands in for a vault, so the broker can be built and tested without one.

It follows the status rules in docs/contract.md. It masks nothing: tests pass `approve`
the text, and the receipt counts the placeholders in `demo/masked.txt`.
"""

import re
import secrets
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from contracts import (
    PLACEHOLDER_PATTERN,
    AnswerRequest,
    IngestRequest,
    Receipt,
    ReleaseResponse,
    SessionStatus,
    ValueKind,
)
from tests.fakes import samples
from vault.errors import register_error_handlers

MASKED = samples.read("masked.txt")
SAMPLE_SECRET = "sample-winter-lamp"  # noqa: S105 - made up
SAMPLE_VALUES = (
    "$2,000,000",
    "$1,000,000",
    "$50,000",
    "john.smith@acme.example",
    "+44 113 496 0123",
)
LIFETIME = timedelta(minutes=30)
FINAL = {
    SessionStatus.CLOSED,
    SessionStatus.REJECTED,
    SessionStatus.EXPIRED,
    SessionStatus.FAILED,
}


def utc_now() -> datetime:
    return datetime.now(UTC)


def contains_name(text: str, name: str) -> bool:
    words = r"\s+".join(re.escape(word) for word in name.split())
    return bool(re.search(rf"(?<!\w){words}(?!\w)", text, re.IGNORECASE))


def is_usable(request: IngestRequest) -> bool:
    try:
        request.document.decode("utf-8")
        key = load_pem_public_key(request.ticket_public_key.encode())
    except ValueError:
        return False
    return isinstance(key, Ed25519PublicKey)


class FakeVault:
    takes_any_document = False
    """For tests of uploads. The counts on the receipt are then still those of the sample."""

    def __init__(self, token: str, clock: Callable[[], datetime] = utc_now) -> None:
        self._clock = clock
        self._expires_at = clock() + LIFETIME
        self._status = SessionStatus.PREPARING
        self.ingested: IngestRequest | None = None
        self.answer: str | None = None
        self._approved_text: str | None = None
        self._approved_at: datetime | None = None
        self._approvals_blocked = 0
        self.app = self._build_app(token)

    @property
    def status(self) -> SessionStatus:
        if self._status not in FINAL and self._clock() >= self._expires_at:
            self._status = SessionStatus.EXPIRED
        return self._status

    def finish(self) -> None:
        """Do what the employee does after reading the answer."""
        assert self.status is SessionStatus.ANSWERED
        self._status = SessionStatus.CLOSED

    def end(self, status: SessionStatus) -> None:
        """End the review without an approval: rejected by the employee, or expired."""
        assert self.status is SessionStatus.IN_REVIEW
        self._status = status

    def approve(self, text: str) -> None:
        """Do what the employee does on the review page. A leak leaves the session in review."""
        assert self.ingested
        assert self.status is SessionStatus.IN_REVIEW
        names = [*SAMPLE_VALUES, *(term.value for term in self.ingested.company_terms)]
        if SAMPLE_SECRET in text or any(contains_name(text, name) for name in names):
            self._approvals_blocked += 1
            return
        self._approved_at = self._clock()
        self._approved_text = text.replace("\r\n", "\n")
        self._status = SessionStatus.APPROVED

    def _build_app(self, token: str) -> FastAPI:
        def require_broker(
            credentials: Annotated[HTTPAuthorizationCredentials, Depends(HTTPBearer())],
        ) -> None:
            if not secrets.compare_digest(credentials.credentials.encode(), token.encode()):
                raise HTTPException(status.HTTP_401_UNAUTHORIZED)

        app = FastAPI(dependencies=[Depends(require_broker)])
        register_error_handlers(app)

        async def ingest(body: IngestRequest) -> None:
            if self.ingested or self.status is SessionStatus.EXPIRED:
                raise HTTPException(status.HTTP_409_CONFLICT)
            if not is_usable(body):
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT)
            # The canned counts and leak rules only fit the sample, so fail loudly on anything else.
            if not self.takes_any_document:
                sample = samples.read("contract.txt")
                assert body.document.decode() == sample, "use the demo contract"
            self.ingested = body
            self._status = SessionStatus.IN_REVIEW

        async def release() -> ReleaseResponse:
            approved = self.status is SessionStatus.APPROVED
            return ReleaseResponse(
                status=self.status, text=self._approved_text if approved else None
            )

        async def submit_answer(body: AnswerRequest) -> None:
            if self.status is not SessionStatus.APPROVED:
                raise HTTPException(status.HTTP_409_CONFLICT)
            self.answer = body.answer
            self._status = SessionStatus.ANSWERED

        async def receipt() -> Receipt:
            if not self.ingested:
                raise HTTPException(status.HTTP_409_CONFLICT)
            placeholders = {m.groups() for m in PLACEHOLDER_PATTERN.finditer(MASKED)}
            return Receipt(
                session_id=self.ingested.session_id,
                employee_id=self.ingested.employee_id,
                status=self.status,
                hidden_values=Counter(ValueKind(kind) for kind, _ in placeholders),
                clues_flagged=1,
                approvals_blocked=self._approvals_blocked,
                approved_at=self._approved_at,
            )

        app.get("/receipt")(receipt)
        app.post("/ingest", status_code=status.HTTP_202_ACCEPTED)(ingest)
        app.get("/release")(release)
        app.post("/answer", status_code=status.HTTP_204_NO_CONTENT)(submit_answer)
        return app
