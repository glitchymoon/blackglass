"""Seams between the parts of the vault, so each part can be built and tested alone."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from contracts import CompanyTerm, SessionStatus, ValueKind


@dataclass(frozen=True)
class HiddenValue:
    original: str = field(repr=False)
    kind: ValueKind
    reason: str
    """Why it was hidden, such as "On the company list". A fixed phrase, never document text."""


@dataclass(frozen=True)
class MaskedDocument:
    """Masked text plus the placeholder map. The map never leaves the vault."""

    text: str = field(repr=False)
    hidden: Mapping[str, HiddenValue] = field(repr=False)
    """By placeholder. Includes secrets, so that leaks of them can be found."""


@dataclass(frozen=True)
class Finding:
    """A span of the text on screen that needs the employee's attention.

    `reason` is a fixed phrase, never document text.
    """

    start: int
    end: int
    reason: str


@dataclass(frozen=True)
class Leak(Finding):
    kind: ValueKind


@dataclass(frozen=True)
class RestoredAnswer:
    text: str = field(repr=False)
    warnings: Sequence[Finding]
    """Spans of `text` with a placeholder the AI changed or made up, such as `[Company 1]`."""


class Engine(Protocol):
    def mask(self, text: str, terms: Sequence[CompanyTerm]) -> MaskedDocument: ...

    def find_leaks(
        self, text: str, masked: MaskedDocument, terms: Sequence[CompanyTerm]
    ) -> list[Leak]:
        """Check the exact text about to be released. Any result blocks approval.

        Finds originals from the map, company terms, and anything the secret rules match.
        """
        ...

    def restore(self, answer: str, masked: MaskedDocument, approved_text: str) -> RestoredAnswer:
        """Put originals back, but only for placeholders the AI was shown in `approved_text`.

        Secrets and every other placeholder stay as they are. A secret the AI was shown is
        expected in an answer, so it gets no warning.
        """
        ...


@dataclass(frozen=True)
class ClueReport:
    findings: Sequence[Finding]
    used_model: bool
    """False if the local model failed or was slow and fixed phrase rules were used instead."""


class ClueFinder(Protocol):
    async def find_clues(self, masked_text: str) -> ClueReport:
        """Flag phrases that identify a client without naming them. Advice only.

        Never raises, and always returns within 45 seconds by falling back to the rules.
        """
        ...


class TicketVerifier(Protocol):
    """Built from one `IngestRequest`, so it knows the key, session and employee to expect."""

    def accept(self, ticket: str) -> bool:
        """Return True the first time a valid ticket is shown. Never raises."""
        ...


@dataclass(frozen=True)
class ReviewPage:
    text: str = field(repr=False)
    """What the edit box holds: the masked text, or the employee's edit after a blocked approval."""
    task: str = field(repr=False)
    hidden: Mapping[str, HiddenValue] = field(repr=False)
    """Lets the page show what each placeholder stands for, and why it was hidden."""
    clues: ClueReport
    """Spans of the masked text. Not shown with an edited `text`, where they no longer line up."""
    leaks: Sequence[Leak]
    csrf: str = field(repr=False)


@dataclass(frozen=True)
class AnswerPage:
    """Shows the original, what the AI saw and the finished answer side by side."""

    original: str = field(repr=False)
    approved_text: str = field(repr=False)
    answer: RestoredAnswer
    csrf: str = field(repr=False)


class PageRenderer(Protocol):
    """Returns complete HTML. Every value passed in is untrusted text and must be escaped."""

    def waiting(self, status: SessionStatus) -> str:
        """Page for `preparing` and `approved`, which reloads itself."""
        ...

    def review(self, page: ReviewPage) -> str: ...

    def answer(self, page: AnswerPage) -> str: ...

    def final(self, status: SessionStatus) -> str:
        """Last page of a session. It must need no further request: the vault is about to go."""
        ...


@dataclass(frozen=True)
class DrillResult:
    blocked: bool
    detail: str
    """What happened, for the employee. Holds nothing from the document."""


class IsolationDrill(Protocol):
    async def run(self) -> DrillResult:
        """Really try to reach a fixed outside address, sending no session data."""
        ...
