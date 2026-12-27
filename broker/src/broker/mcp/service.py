"""What the three tools do. Every `ToolError` message here is read by the AI tool."""

import asyncio
import base64
import contextlib
import logging
from collections import deque
from collections.abc import AsyncGenerator, Sequence
from time import monotonic
from typing import Final
from uuid import UUID, uuid4

import anyio
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, TypeAdapter

from broker.interfaces import (
    DocumentSource,
    Session,
    SessionStore,
    SourceDocument,
    TicketSigner,
    VaultAccess,
    VaultClient,
    VaultConflictError,
    VaultManager,
    VaultUnavailableError,
)
from broker.mcp.settings import McpSettings
from contracts import AnswerRequest, CompanyTerm, IngestRequest, ReleaseResponse, SessionStatus

logger = logging.getLogger(__name__)

POLL_SECONDS: Final = 2.0
_DESTROY_TIMEOUT: Final = 30.0
# A match tells the AI tool that a file has those words in its title, and the title can name a
# company that masking would hide. So requests that open no session are limited, per employee.
# That includes one cancelled on the way, which only a right guess gives time for. This slows
# guessing down; it cannot rule it out.
MAX_MISSES: Final = 10
_MISSES_KEPT_SECONDS: Final = 10 * 60
_WAITING: Final = frozenset({SessionStatus.PREPARING, SessionStatus.IN_REVIEW})

NO_SESSION: Final = (
    "There is no such session. It may be over. If the employee still needs the file, "
    "call request_document again."
)
NO_MATCH: Final = (
    "No single file matched the description. Describe the file in a few words, by its title, "
    "type or parties, or ask the employee which file they mean."
)
TOO_MANY_MISSES: Final = (
    "Too many requests opened no session, whether no file matched or something failed. Wait ten "
    "minutes, then try again with the file's exact title from the employee."
)
TOO_MANY: Final = (
    "The employee has too many open sessions. Use one you already have, or ask the employee to "
    "finish or reject one, then try again."
)
NO_SOURCE: Final = (
    "The file store could not be read. Try again in a moment. If it keeps failing, tell the "
    "employee."
)
NOT_OPENED: Final = (
    "A review session could not be opened. Try again in a moment. If it keeps failing, tell the "
    "employee."
)
NO_ANSWER_FROM_VAULT: Final = "The review service did not answer. Try again in a moment."
NOT_TAKEN: Final = {
    SessionStatus.PREPARING: "The employee has not approved anything yet. Call "
    "get_approved_context until the status is approved, then submit.",
    SessionStatus.IN_REVIEW: "The employee has not approved anything yet. Call "
    "get_approved_context until the status is approved, then submit.",
    SessionStatus.APPROVED: NO_ANSWER_FROM_VAULT,
    SessionStatus.ANSWERED: "An answer was already submitted for this session. The employee "
    "reads it at the approval link.",
    SessionStatus.CLOSED: "The employee has finished this session, so it takes no answer.",
    SessionStatus.REJECTED: "The employee rejected this request. Do not retry. Ask them how to "
    "continue.",
    SessionStatus.EXPIRED: "The session expired. If the employee still wants this, call "
    "request_document again.",
    SessionStatus.FAILED: "The file could not be prepared for review. Tell the employee.",
}


class ReviewLink(BaseModel):
    session_id: str
    approval_url: str


class ApprovedContext(BaseModel):
    status: SessionStatus
    text: str | None = None


class SubmittedAnswer(BaseModel):
    status: SessionStatus
    approval_url: str


def load_company_terms(settings: McpSettings) -> tuple[CompanyTerm, ...]:
    content = settings.company_terms_file.read_bytes()
    try:
        return TypeAdapter(tuple[CompanyTerm, ...]).validate_json(content)
    except ValueError:
        pass
    # A validation error can quote the file, which names clients.
    raise ValueError("The company terms file is not valid.")


def _log_failure(error: Exception) -> None:
    # Only the type: the message can hold anything, including document text.
    logger.error("Could not open a session: %s", type(error).__name__)


class SessionService:
    def __init__(
        self,
        settings: McpSettings,
        *,
        source: DocumentSource,
        manager: VaultManager,
        store: SessionStore,
        vaults: VaultClient,
        signer: TicketSigner,
    ) -> None:
        self._settings = settings
        self._terms = load_company_terms(settings)
        self._source = source
        self._manager = manager
        self._store = store
        self._vaults = vaults
        self._signer = signer
        # Sessions still being opened, so that calls made at once cannot pass the limit.
        self._opening: dict[UUID, str] = {}
        self._misses: dict[str, deque[float]] = {}

    async def request_document(
        self, employee_id: str, description: str, task: str, *, session_id: UUID | None = None
    ) -> ReviewLink:
        """Open a session. A caller that must follow its vault even on failure picks a new ID."""
        session_id = session_id or uuid4()
        async with self._place(session_id, employee_id):
            document = await self._fetch(employee_id, description)
            await self._open(session_id, employee_id, task, document.content, self._terms)
        return self._link(session_id)

    async def open_upload(
        self,
        employee_id: str,
        content: bytes,
        task: str,
        *,
        names: Sequence[CompanyTerm],
        session_id: UUID,
    ) -> ReviewLink:
        """Open a session for bytes that a person sent. Never offer this to an AI tool.

        Only `names` are hidden by name. With the company's own list, a stranger could find out
        who is on it by uploading guesses.
        """
        async with self._place(session_id, employee_id):
            await self._open(session_id, employee_id, task, content, names)
        return self._link(session_id)

    @contextlib.asynccontextmanager
    async def _place(self, session_id: UUID, employee_id: str) -> AsyncGenerator[None]:
        """Hold one of the employee's places while a session opens, or refuse."""
        sessions = await self._store.list_all()
        # No await from here to the reservation, or two calls could both take the last place.
        taken = {s.session_id for s in sessions if s.employee_id == employee_id}
        taken |= {key for key, owner in self._opening.items() if owner == employee_id}
        if len(taken) >= self._settings.max_sessions_per_employee:
            raise ToolError(TOO_MANY)
        misses = self._misses.setdefault(employee_id, deque())
        while misses and monotonic() - misses[0] > _MISSES_KEPT_SECONDS:
            misses.popleft()
        if len(misses) >= MAX_MISSES:
            raise ToolError(TOO_MANY_MISSES)
        # Counted first and taken back on success, so calls made at once cannot pass the limit.
        started_at = monotonic()
        misses.append(started_at)
        self._opening[session_id] = employee_id
        try:
            yield
        finally:
            del self._opening[session_id]
        with contextlib.suppress(ValueError):  # a slow start can outlive its own entry
            misses.remove(started_at)

    async def approved_context(self, employee_id: str, session_id: str) -> ApprovedContext:
        session = await self._own_session(employee_id, session_id)
        release: ReleaseResponse | None = None
        with anyio.move_on_after(self._settings.wait_seconds):
            while True:
                release = await self._release(session)
                if release.status not in _WAITING:
                    break
                await anyio.sleep(POLL_SECONDS)
                await self._own_session(employee_id, session_id)
        if release is None:
            raise ToolError(NO_ANSWER_FROM_VAULT)
        return ApprovedContext(status=release.status, text=release.text)

    async def submit_answer(
        self, employee_id: str, session_id: str, answer: str
    ) -> SubmittedAnswer:
        session = await self._own_session(employee_id, session_id)
        failure: Exception | None = None
        try:
            await self._vaults.submit_answer(session.vault, AnswerRequest(answer=answer))
        except (VaultConflictError, VaultUnavailableError) as error:
            failure = error
        if isinstance(failure, VaultConflictError):
            raise ToolError(NOT_TAKEN[(await self._release(session)).status])
        if failure is not None:
            await self._own_session(employee_id, session_id)
            raise ToolError(NO_ANSWER_FROM_VAULT)
        return SubmittedAnswer(
            status=SessionStatus.ANSWERED, approval_url=self._approval_url(session.session_id)
        )

    async def _fetch(self, employee_id: str, description: str) -> SourceDocument:
        failed = NO_SOURCE
        try:
            document = await self._source.fetch(employee_id, description)
            if document is not None:
                return document
            failed = NO_MATCH
        except Exception as error:
            _log_failure(error)
        raise ToolError(failed)

    async def _open(
        self,
        session_id: UUID,
        employee_id: str,
        task: str,
        content: bytes,
        terms: Sequence[CompanyTerm],
    ) -> None:
        try:
            await self._start_vault(session_id, employee_id, task, content, terms)
            return
        except Exception as error:
            _log_failure(error)
        raise ToolError(NOT_OPENED)

    async def _start_vault(
        self,
        session_id: UUID,
        employee_id: str,
        task: str,
        content: bytes,
        terms: Sequence[CompanyTerm],
    ) -> None:
        started = False
        try:
            vault = await self._create_vault(session_id)
            await self._store.add(Session(session_id, employee_id, vault))
            request = IngestRequest(
                session_id=session_id,
                employee_id=employee_id,
                task=task,
                document=base64.b64encode(content),
                company_terms=tuple(terms),
                ticket_public_key=self._signer.public_key_pem,
            )
            await self._vaults.ingest(vault, request)
            started = True
        finally:
            # Also on cancellation, which is why this is not an `except`.
            if not started:
                await self._discard(session_id)

    async def _create_vault(self, session_id: UUID) -> VaultAccess:
        """Run `create` in a task of its own, so that cancelling a call cancels it only once.

        A cancel scope repeats a cancellation until the work ends. The real manager rolls back on
        the first one and then raises a new `CancelledError`, which the scope would not recognise,
        and the employee's whole MCP session would be lost with it.
        """
        creating = asyncio.ensure_future(self._manager.create(session_id))
        try:
            # `wait`, because awaiting the task itself would pass every cancellation on to it.
            await asyncio.wait([creating])
        finally:
            if not creating.done():
                creating.cancel()
                with anyio.CancelScope(shield=True):
                    await asyncio.wait([creating])
            if not creating.cancelled():
                # Marks an error as seen, or asyncio would later log its message.
                creating.exception()
        return creating.result()

    async def _discard(self, session_id: UUID) -> None:
        # Shielded: the call may be being cancelled, and the vault must still go.
        with anyio.CancelScope(shield=True):
            try:
                with anyio.fail_after(_DESTROY_TIMEOUT):
                    await self._manager.destroy(session_id)
            except Exception as error:
                # The lifecycle watcher destroys a vault that has no session.
                logger.error("Could not destroy a vault: %s", type(error).__name__)
            await self._store.remove(session_id)

    async def _own_session(self, employee_id: str, session_id: str) -> Session:
        try:
            key = UUID(session_id)
        except ValueError:
            key = None
        session = None if key is None else await self._store.get(key)
        # One message for both, so that nobody can tell another's session exists.
        if session is None or session.employee_id != employee_id:
            raise ToolError(NO_SESSION)
        return session

    async def _release(self, session: Session) -> ReleaseResponse:
        try:
            return await self._vaults.release(session.vault)
        except (VaultConflictError, VaultUnavailableError):
            pass
        # The vault may have been destroyed since the session was looked up.
        await self._own_session(session.employee_id, str(session.session_id))
        raise ToolError(NO_ANSWER_FROM_VAULT)

    def _link(self, session_id: UUID) -> ReviewLink:
        return ReviewLink(session_id=str(session_id), approval_url=self._approval_url(session_id))

    def _approval_url(self, session_id: UUID) -> str:
        return f"{self._settings.public_url}/sessions/{session_id}"
