"""Stands in for a vault, so the broker can be built and tested without one.

It follows the status rules in docs/contract.md. It masks nothing: tests pass `approve`
the text, and the receipt counts the placeholders in `demo/masked.txt`.
"""

import secrets
from collections import Counter
from datetime import UTC, datetime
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


def is_usable(request: IngestRequest) -> bool:
    try:
        request.document.decode("utf-8")
        key = load_pem_public_key(request.ticket_public_key.encode())
    except ValueError:
        return False
    return isinstance(key, Ed25519PublicKey)


class FakeVault:
    def __init__(self, token: str) -> None:
        self.status = SessionStatus.PREPARING
        self.ingested: IngestRequest | None = None
        self.answer: str | None = None
        self._approved_text: str | None = None
        self._approved_at: datetime | None = None
        self._approvals_blocked = 0
        self.app = self._build_app(token)

    def approve(self, text: str) -> None:
        """Do what the employee does on the review page. A leak leaves the session in review."""
        assert self.ingested
        assert self.status is SessionStatus.IN_REVIEW
        if any(term.value in text for term in self.ingested.company_terms):
            self._approvals_blocked += 1
            return
        self._approved_at = datetime.now(UTC)
        self._approved_text = text.replace("\r\n", "\n")
        self.status = SessionStatus.APPROVED

    def _build_app(self, token: str) -> FastAPI:
        def require_broker(
            credentials: Annotated[HTTPAuthorizationCredentials, Depends(HTTPBearer())],
        ) -> None:
            if not secrets.compare_digest(credentials.credentials.encode(), token.encode()):
                raise HTTPException(status.HTTP_401_UNAUTHORIZED)

        app = FastAPI(dependencies=[Depends(require_broker)])
        register_error_handlers(app)

        async def ingest(body: IngestRequest) -> None:
            if self.ingested:
                raise HTTPException(status.HTTP_409_CONFLICT)
            if not is_usable(body):
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT)
            self.ingested = body
            self.status = SessionStatus.IN_REVIEW

        async def release() -> ReleaseResponse:
            approved = self.status is SessionStatus.APPROVED
            return ReleaseResponse(
                status=self.status, text=self._approved_text if approved else None
            )

        async def submit_answer(body: AnswerRequest) -> None:
            if self.status is not SessionStatus.APPROVED:
                raise HTTPException(status.HTTP_409_CONFLICT)
            self.answer = body.answer
            self.status = SessionStatus.ANSWERED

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
