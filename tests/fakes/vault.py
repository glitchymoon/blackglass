"""Stands in for a vault, so the broker can be built and tested without one.

It follows the status rules in docs/contract.md but reads canned text from `demo/`.
"""

import secrets
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from contracts import AnswerRequest, IngestRequest, ReleaseResponse, SessionStatus
from tests.fakes import samples


class FakeVault:
    def __init__(self, token: str) -> None:
        self.status = SessionStatus.PREPARING
        self.ingested: IngestRequest | None = None
        self.answer: str | None = None
        self.app = self._build_app(token)

    def approve(self) -> None:
        """Do what the employee does on the review page."""
        assert self.status is SessionStatus.IN_REVIEW
        self.status = SessionStatus.APPROVED

    def _build_app(self, token: str) -> FastAPI:
        def require_broker(
            credentials: Annotated[HTTPAuthorizationCredentials, Depends(HTTPBearer())],
        ) -> None:
            if not secrets.compare_digest(credentials.credentials.encode(), token.encode()):
                raise HTTPException(status.HTTP_401_UNAUTHORIZED)

        app = FastAPI(dependencies=[Depends(require_broker)])

        async def ingest(body: IngestRequest) -> None:
            if self.ingested:
                raise HTTPException(status.HTTP_409_CONFLICT)
            self.ingested = body
            self.status = SessionStatus.IN_REVIEW

        async def release() -> ReleaseResponse:
            approved = self.status is SessionStatus.APPROVED
            return ReleaseResponse(
                status=self.status, text=samples.read("approved.txt") if approved else None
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
