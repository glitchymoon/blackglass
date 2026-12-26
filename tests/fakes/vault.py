"""Stands in for a vault, so the broker can be built and tested without one.

It follows the status rules in docs/contract.md. It masks nothing: tests pass `approve` the text.
"""

import secrets
from typing import Annotated

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from contracts import AnswerRequest, IngestRequest, ReleaseResponse, SessionStatus
from vault.errors import register_error_handlers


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
        self.app = self._build_app(token)

    def approve(self, text: str) -> None:
        """Do what the employee does on the review page. A leak leaves the session in review."""
        assert self.ingested
        assert self.status is SessionStatus.IN_REVIEW
        if any(term.value in text for term in self.ingested.company_terms):
            return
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

        app.post("/ingest", status_code=status.HTTP_202_ACCEPTED)(ingest)
        app.get("/release")(release)
        app.post("/answer", status_code=status.HTTP_204_NO_CONTENT)(submit_answer)
        return app
