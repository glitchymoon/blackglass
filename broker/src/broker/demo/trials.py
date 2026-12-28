"""Opens a session for each visitor, and answers it in place of an AI tool."""

import asyncio
import logging
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from enum import Enum, auto
from time import monotonic
from typing import Final
from uuid import UUID, uuid4

from mcp.server.mcpserver.exceptions import ToolError

from broker.demo.settings import DemoSettings
from broker.demo.upload import Upload
from broker.interfaces import SessionStore
from broker.login.guesses import GuessLimiter
from broker.mcp.service import TOO_MANY, SessionService
from contracts import PLACEHOLDER_PATTERN, SessionStatus, ValueKind

logger = logging.getLogger(__name__)

TASK: Final = "List the main risks in this contract."
LABEL: Final = (
    "DEMO ANSWER, written in advance: no AI is connected to this public page. In the real "
    "product your own AI tool writes it from the approved text, and the vault puts the names back."
)
UPLOAD_TASK: Final = "List some of the names and amounts in this document."
UPLOAD_LABEL: Final = (
    "DEMO ANSWER, made from a fixed template: no AI is connected to this public page. In the "
    "real product your own AI tool writes it from the approved text."
)
_MAX_EXAMPLES: Final = 5
# The vault's own are far shorter, but a document can hold one with any number of digits.
_MAX_PLACEHOLDER_LENGTH: Final = 20
# Without secrets, which the vault never puts back.
_KIND_NAMES: Final = {
    ValueKind.COMPANY: "Company",
    ValueKind.PERSON: "Person",
    ValueKind.AMOUNT: "Amount",
    ValueKind.EMAIL: "Email address",
    ValueKind.PHONE: "Phone number",
    ValueKind.BIRTHDATE: "Date of birth",
}
_STARTS_PER_ADDRESS: Final = 5
_POLL_SECONDS: Final = 2.0
# No vault gets older than this.
_MAX_SECONDS: Final = 35 * 60
# Finished ones are kept only to lead a visitor to their receipt.
_MAX_FINISHED: Final = 100
_FINAL: Final = frozenset(
    {SessionStatus.CLOSED, SessionStatus.REJECTED, SessionStatus.EXPIRED, SessionStatus.FAILED}
)


class Stage(Enum):
    OPENING = auto()
    OPEN = auto()
    ENDING = auto()
    """The review is over, but its vault is still being removed."""
    ENDED = auto()
    FAILED = auto()
    """The session never opened."""


class Refusal(Enum):
    FULL = auto()
    STILL_ENDING = auto()
    TOO_OFTEN = auto()


@dataclass
class Trial:
    task: asyncio.Task[None] = field(init=False)
    session_id: UUID = field(default_factory=uuid4)
    opened: bool = False
    too_many_open: bool = False
    is_upload: bool = False
    upload: Upload | None = field(default=None, repr=False)
    """Only until the session starts to open."""

    def stage(self, open_ids: set[UUID]) -> Stage:
        if not self.task.done():
            return Stage.OPEN if self.opened else Stage.OPENING
        if not self.opened:
            return Stage.FAILED
        return Stage.ENDING if self.session_id in open_ids else Stage.ENDED


@dataclass(frozen=True)
class _Places:
    refusal: Refusal | None
    returning: bool
    """This person has a review already."""
    finished: list[str]


def example_answer(approved_text: str) -> str:
    """Name a few placeholders of the approved text, and quote nothing else from it."""
    examples: dict[str, str] = {}
    for match in PLACEHOLDER_PATTERN.finditer(approved_text):
        kind = _KIND_NAMES.get(ValueKind(match[1]))
        if kind and len(match[0]) <= _MAX_PLACEHOLDER_LENGTH:
            examples[match[0]] = f"- {kind}: {match[0]}"
        if len(examples) == _MAX_EXAMPLES:
            break
    if not examples:
        return (
            "The text you approved has no hidden names or amounts, so there is nothing to put "
            "back here. Passwords always stay hidden."
        )
    return "\n".join(
        (
            "Some of the placeholders in the text you approved:",
            "",
            *examples.values(),
            "",
            "An AI would see only placeholders here. Where this vault had hidden something, it "
            "put the real value back, for you alone.",
        )
    )


class Trials:
    """Each person has one trial at a time. Run `lifespan` inside that of the vaults."""

    def __init__(
        self,
        settings: DemoSettings,
        service: SessionService,
        sessions: SessionStore,
        *,
        holds_vault: Callable[[UUID], bool],
        home_url: str,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._settings = settings
        self._service = service
        self._sessions = sessions
        self._holds_vault = holds_vault
        self._limiter = GuessLimiter(_STARTS_PER_ADDRESS, clock)
        self._trials: dict[str, Trial] = {}
        self._answer = ""
        # The vault's last page has no way back, and no page of the broker comes after it.
        self._way_back = f"After Finish, open {home_url} for your receipt or to start again."
        if settings.enabled:
            prepared = settings.answer_file.read_text(encoding="utf-8").strip()
            self._answer = f"{LABEL}\n\n{prepared}\n\n{self._way_back}"

    @asynccontextmanager
    async def lifespan(self) -> AsyncGenerator[None]:
        try:
            yield
        finally:
            tasks = [trial.task for trial in self._trials.values()]
            for task in tasks:
                task.cancel()
            # One still opening its session first removes the vault it had begun.
            await asyncio.gather(*tasks, return_exceptions=True)
            self._trials.clear()

    async def find(self, person: str) -> tuple[Stage, Trial] | None:
        open_ids = await self._open_ids()
        trial = self._trials.get(person)
        return trial and (trial.stage(open_ids), trial)

    async def start(self, person: str, address: str, *, logged_in: bool) -> Refusal | None:
        """Give this person a trial of the sample, or leave them the one they have.

        Someone who still needs a login counts as a start even then, because each login takes up
        memory.
        """
        # No await after this one, or two visitors could both take the last place.
        places = self._places(person, await self._open_ids())
        if places.refusal is not None:
            return places.refusal
        if not (places.returning and logged_in) and not self._limiter.allow(address):
            return Refusal.TOO_OFTEN
        self._begin(person, places, Trial())
        return None

    async def admit_upload(self, person: str, address: str) -> Refusal | None:
        """Count a start before the file is read. This takes no place yet.

        A refused file counts too, or one address could send any number of them.
        """
        places = self._places(person, await self._open_ids())
        if places.refusal is not None:
            return places.refusal
        return None if self._limiter.allow(address) else Refusal.TOO_OFTEN

    async def start_upload(self, person: str, upload: Upload) -> Refusal | None:
        """Like `start`, for a file that `admit_upload` let in."""
        # As in `start`, no await after this one.
        places = self._places(person, await self._open_ids())
        if places.refusal is None:
            self._begin(person, places, Trial(is_upload=True, upload=upload))
        return places.refusal

    def _places(self, person: str, open_ids: set[UUID]) -> _Places:
        stages = {key: trial.stage(open_ids) for key, trial in self._trials.items()}
        returning = stages.get(person) in (Stage.OPENING, Stage.OPEN)
        # A start that failed keeps its place too, until its vault is known to be gone.
        finished = [
            key
            for key, stage in stages.items()
            if stage in (Stage.ENDED, Stage.FAILED)
            and not self._holds_vault(self._trials[key].session_id)
        ]
        refusal = None
        if person in stages and not returning and person not in finished:
            refusal = Refusal.STILL_ENDING
        elif not returning and len(stages) - len(finished) >= self._settings.max_sessions:
            refusal = Refusal.FULL
        return _Places(refusal, returning, finished)

    def _begin(self, person: str, places: _Places, trial: Trial) -> None:
        if places.returning:
            return
        for key in places.finished[:-_MAX_FINISHED]:
            del self._trials[key]
        # Taken out first, so that the newest is always last.
        self._trials.pop(person, None)
        self._trials[person] = trial
        trial.task = asyncio.create_task(self._run(person, trial))

    async def _open_ids(self) -> set[UUID]:
        return {session.session_id for session in await self._sessions.list_all()}

    async def _run(self, person: str, trial: Trial) -> None:
        try:
            async with asyncio.timeout(_MAX_SECONDS):
                await self._open(person, trial)
                trial.opened = True
                await self._answer_once_approved(person, trial)
        except ToolError as error:
            trial.too_many_open = str(error) == TOO_MANY
        except Exception as error:
            # Only the type: the message can hold anything, including document text.
            logger.error("A demo session stopped early: %s", type(error).__name__)

    async def _open(self, person: str, trial: Trial) -> None:
        # Held by this call alone, so that the text is let go as soon as the vault has it.
        upload, trial.upload = trial.upload, None
        if upload is None:
            await self._service.request_document(
                person, self._settings.document, TASK, session_id=trial.session_id
            )
        else:
            await self._service.open_upload(
                person,
                upload.content,
                UPLOAD_TASK,
                names=upload.names,
                session_id=trial.session_id,
            )

    def _answer_for(self, trial: Trial, approved_text: str) -> str:
        if not trial.is_upload:
            return self._answer
        return f"{UPLOAD_LABEL}\n\n{example_answer(approved_text)}\n\n{self._way_back}"

    async def _answer_once_approved(self, person: str, trial: Trial) -> None:
        """Runs until the session is over, because it keeps the visitor's place."""
        session_id = trial.session_id
        while await self._sessions.get(session_id) is not None:
            try:
                context = await self._service.approved_context(person, str(session_id))
                if context.status in _FINAL:
                    return
                if context.status is SessionStatus.APPROVED:
                    answer = self._answer_for(trial, context.text or "")
                    await self._service.submit_answer(person, str(session_id), answer)
            except ToolError:
                # The vault did not answer, or its session has just ended. The next round tells.
                pass
            await asyncio.sleep(_POLL_SECONDS)
