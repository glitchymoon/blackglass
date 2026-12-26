"""Seams between the parts of the vault, so each part can be built and tested alone."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from contracts import CompanyTerm, SessionStatus, ValueKind


@dataclass(frozen=True)
class MaskedDocument:
    """Masked text plus the placeholder map. The map never leaves the vault."""

    text: str
    originals: Mapping[str, str] = field(repr=False)
    """Placeholder to original value. Includes secrets, so that leaks of them can be found."""


@dataclass(frozen=True)
class Finding:
    """A span of the text on screen that needs the employee's attention."""

    start: int
    end: int
    reason: str


@dataclass(frozen=True)
class Leak(Finding):
    kind: ValueKind


class Engine(Protocol):
    def mask(self, text: str, terms: Sequence[CompanyTerm]) -> MaskedDocument: ...

    def find_leaks(
        self, text: str, masked: MaskedDocument, terms: Sequence[CompanyTerm]
    ) -> list[Leak]:
        """Check the exact text about to be released. Any result blocks approval.

        Finds originals from the map, company terms, and anything the secret rules match.
        """
        ...

    def restore(self, answer: str, masked: MaskedDocument, approved_text: str) -> str:
        """Put originals back, but only for placeholders the AI was shown in `approved_text`.

        Secrets and every other placeholder stay as they are.
        """
        ...


class ClueFinder(Protocol):
    async def find_clues(self, masked_text: str) -> list[Finding]:
        """Flag phrases that identify a client without naming them. Advice only: never raises."""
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
    clues: Sequence[Finding]
    leaks: Sequence[Leak]
    csrf: str = field(repr=False)


@dataclass(frozen=True)
class AnswerPage:
    restored_answer: str = field(repr=False)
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
