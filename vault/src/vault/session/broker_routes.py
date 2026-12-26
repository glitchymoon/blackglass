import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from contracts import AnswerRequest, IngestRequest, Receipt, ReleaseResponse
from vault.session.settings import SessionSettings
from vault.session.state import Session


def create_broker_router(session: Session, settings: SessionSettings) -> APIRouter:
    token = settings.broker_token.get_secret_value().encode()

    async def require_broker(
        credentials: Annotated[HTTPAuthorizationCredentials, Depends(HTTPBearer())],
    ) -> None:
        if not secrets.compare_digest(credentials.credentials.encode(), token):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED)

    async def ingest(body: IngestRequest) -> None:
        """Take the one document this vault will ever hold, and start masking it."""
        session.ingest(body)

    async def release() -> ReleaseResponse:
        """Return the status, with the approved text only while the status is `approved`."""
        return session.release()

    async def submit_answer(body: AnswerRequest) -> None:
        """Take the AI's answer and restore the names in it, for the employee only."""
        await session.submit_answer(body.answer)

    async def receipt() -> Receipt:
        """Return the counts of what happened so far. They outlive the document."""
        return session.receipt()

    router = APIRouter(tags=["broker"], dependencies=[Depends(require_broker)])
    router.post("/ingest", status_code=status.HTTP_202_ACCEPTED, summary="Take the document")(
        ingest
    )
    router.get("/release", status_code=status.HTTP_200_OK, summary="Read the approved text")(
        release
    )
    router.post("/answer", status_code=status.HTTP_204_NO_CONTENT, summary="Hand in the answer")(
        submit_answer
    )
    router.get("/receipt", status_code=status.HTTP_200_OK, summary="Read the receipt")(receipt)
    return router
