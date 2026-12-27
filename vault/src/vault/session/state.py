"""The one session a vault holds.

Everything here runs on the event loop, and only slow engine work goes to a thread. Code without an
`await` is therefore one step that no other request can interrupt, and needs no lock.
"""

import asyncio
import logging
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import ClassVar, Final

from fastapi import HTTPException, status

from contracts import (
    MAX_DOCUMENT_BYTES,
    CompanyTerm,
    IngestRequest,
    Receipt,
    ReleaseResponse,
    SessionStatus,
    ValueKind,
)
from vault.interfaces import (
    ClueFinder,
    ClueReport,
    DrillResult,
    Engine,
    IsolationDrill,
    Leak,
    MaskedDocument,
    RestoredAnswer,
    TicketVerifier,
    TicketVerifierFactory,
)
from vault.session.readable import BLANK, readable, without_unseen

LIFETIME: Final = timedelta(minutes=30)
# Bodies are read before any token or cookie is checked. Masking and form encoding can each make a
# document several times longer, so an approval may be longer than a document.
MAX_BODY_BYTES: Final = 10 * MAX_DOCUMENT_BYTES
_FORM_BYTES: Final = 10_000  # for the CSRF token and the form's own lines

logger = logging.getLogger(__name__)


# Each state owns the document data it needs, so replacing the state drops that data.
@dataclass(frozen=True)
class Empty:
    status: ClassVar = SessionStatus.PREPARING


@dataclass(frozen=True)
class Preparing:
    status: ClassVar = SessionStatus.PREPARING
    original: str = field(repr=False)
    task: str = field(repr=False)
    terms: Sequence[CompanyTerm] = field(repr=False)


@dataclass(frozen=True)
class InReview:
    status: ClassVar = SessionStatus.IN_REVIEW
    document: Preparing
    masked: MaskedDocument
    clues: ClueReport


@dataclass(frozen=True)
class Approved:
    status: ClassVar = SessionStatus.APPROVED
    review: InReview
    text: str = field(repr=False)


@dataclass(frozen=True)
class Answered:
    status: ClassVar = SessionStatus.ANSWERED
    approved: Approved
    answer: RestoredAnswer


@dataclass(frozen=True)
class Ended:
    status: SessionStatus


type State = Empty | Preparing | InReview | Approved | Answered | Ended


def _wrong_status() -> HTTPException:
    return HTTPException(
        status.HTTP_409_CONFLICT, detail="Not allowed in the current session status."
    )


async def run_slow[**P, T](work: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Run work on document text in a thread. A failure becomes a plain 500 that says nothing."""
    try:
        return await asyncio.to_thread(work, *args, **kwargs)
    except Exception as error:
        # Also hides an HTTPException, whose detail FastAPI would send to the caller.
        logger.error("Work on the document failed: %s", type(error).__name__)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR) from None


class Session:
    def __init__(
        self,
        *,
        engine: Engine,
        clue_finder: ClueFinder,
        drill: IsolationDrill,
        ticket_verifier: TicketVerifierFactory,
        clock: Callable[[], datetime],
    ) -> None:
        self._engine = engine
        self._clue_finder = clue_finder
        self._drill = drill
        self._make_verifier = ticket_verifier
        self._clock = clock
        self._expires_at = clock() + LIFETIME
        self._state: State = Empty()
        self._verifier: TicketVerifier | None = None
        self._receipt: Receipt | None = None
        self._preparation: asyncio.Task[None] | None = None

    @property
    def state(self) -> State:
        """The state after comparing the clock with the deadline. Never read `_state` instead."""
        if not isinstance(self._state, Ended) and self._clock() >= self._expires_at:
            self._end(SessionStatus.EXPIRED)
        return self._state

    def require[S](self, kind: type[S]) -> S:
        state = self.state
        if not isinstance(state, kind):
            raise _wrong_status()
        return state

    def require_unchanged(self, before: State) -> None:
        """Call after slow work, right before using its result."""
        if self.state is not before:
            raise _wrong_status()

    def ingest(self, request: IngestRequest) -> None:
        self.require(Empty)
        try:
            original = request.document.decode("utf-8")
            # A verifier outlives the document and may keep its request, so it gets no text.
            verifier = self._make_verifier(
                request.model_copy(update={"document": b"", "task": "", "company_terms": ()})
            )
        except ValueError:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Request validation failed."
            ) from None
        self._verifier = verifier
        self._receipt = Receipt(
            session_id=request.session_id,
            employee_id=request.employee_id,
            status=SessionStatus.PREPARING,
            hidden_values={},
            clues_flagged=0,
            approvals_blocked=0,
        )
        # Cleaned like the document, or a term could no longer be found in it.
        terms = tuple(
            term.model_copy(update={"value": value})
            for term in request.company_terms
            if (value := readable(term.value).strip())
        )
        document = Preparing(original, readable(request.task), terms)
        self._state = document
        self._preparation = asyncio.create_task(self._prepare(document))

    def accept_ticket(self, ticket: str) -> bool:
        return self._verifier is not None and self._verifier.accept(ticket)

    def release(self) -> ReleaseResponse:
        state = self.state
        return ReleaseResponse(
            status=state.status, text=state.text if isinstance(state, Approved) else None
        )

    def receipt(self) -> Receipt:
        return self._taken_receipt().model_copy(update={"status": self.state.status})

    async def approve(self, text: str) -> Sequence[Leak]:
        """Approve exactly `text`, or return the leaks that keep the session in review."""
        review = self.require(InReview)
        leaks = await run_slow(self._engine.find_leaks, text, review.masked, review.document.terms)
        self.require_unchanged(review)
        receipt = self._taken_receipt()
        if leaks:
            self._update_receipt(approvals_blocked=receipt.approvals_blocked + 1)
        else:
            self._update_receipt(approved_at=self._clock())
            self._state = Approved(review, text)
        return leaks

    def reject(self) -> None:
        self.require(InReview)
        self._end(SessionStatus.REJECTED)

    async def submit_answer(self, answer: str) -> None:
        approved = self.require(Approved)
        restored = await run_slow(
            self._engine.restore, readable(answer), approved.review.masked, approved.text
        )
        self.require_unchanged(approved)
        self._state = Answered(approved, restored)

    def finish(self) -> None:
        self.require(Answered)
        self._end(SessionStatus.CLOSED)

    async def run_drill(self) -> DrillResult:
        self._refuse_if_ended()
        result = await self._drill.run()
        self._refuse_if_ended()
        self._update_receipt(drill_blocked=result.blocked)
        return result

    def _mask(self, document: Preparing) -> MaskedDocument:
        text = without_unseen(document.original)
        if BLANK in text:
            text = self._close_blanks_in_secrets(text, document.terms)
        masked = self._engine.mask(readable(text), document.terms)
        # The approval form sends the text back with CRLF line endings, also for a lone CR.
        breaks = masked.text.count("\n") + masked.text.count("\r")
        if len(masked.text.encode()) + breaks > MAX_BODY_BYTES - _FORM_BYTES:
            raise ValueError("the masked text would not fit in an approval")
        return masked

    def _close_blanks_in_secrets(self, text: str, terms: Sequence[CompanyTerm]) -> str:
        """Join a password that holds a blank, or only its first half would be hidden."""
        hidden = self._engine.mask(text, terms).hidden.values()
        secrets = {value.original for value in hidden if value.kind is ValueKind.SECRET}
        for secret in sorted(secrets, key=len, reverse=True):
            text = text.replace(secret, secret.replace(BLANK, ""))
        return text

    async def _prepare(self, document: Preparing) -> None:
        try:
            masked = await asyncio.to_thread(self._mask, document)
            if self.state is not document:
                return
            clues = await self._clue_finder.find_clues(masked.text)
        except Exception as error:
            # Only the type: the message and traceback may hold document text.
            logger.error("Could not prepare the document: %s", type(error).__name__)
            if self.state is document:
                self._end(SessionStatus.FAILED)
            return
        if self.state is document:
            self._update_receipt(
                hidden_values=Counter(value.kind for value in masked.hidden.values()),
                clues_flagged=len(clues.findings),
            )
            self._state = InReview(document, masked, clues)

    def _end(self, final: SessionStatus) -> None:
        self._state = Ended(final)
        if self._preparation:
            # A clue check still running would otherwise hold the text for up to 45 seconds, and a
            # cancelled task keeps its variables for as long as something refers to it.
            self._preparation.cancel()
            self._preparation = None

    def _refuse_if_ended(self) -> None:
        if isinstance(self.state, Ended):
            raise _wrong_status()

    def _taken_receipt(self) -> Receipt:
        if self._receipt is None:
            raise _wrong_status()
        return self._receipt

    def _update_receipt(self, **changes: object) -> None:
        self._receipt = self._taken_receipt().model_copy(update=changes)
