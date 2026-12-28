"""Seams between the parts of the vault, so each part can be built and tested alone."""

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from contracts import CompanyTerm, IngestRequest, SessionStatus, ValueKind


class Reason(StrEnum):
    """Every reason the page can show. Fixed phrases, so none can carry document text."""

    COMPANY_LIST = "On the company list"
    FOUND = "Found automatically"
    FOUND_BY_MODEL = "Found by the local AI name model"
    SECRET = "Looks like a password or key"  # noqa: S105 - a label, not a credential
    AMOUNT = "Looks like an amount of money"
    EMAIL = "Looks like an email address"
    PHONE = "Looks like a phone number"
    BIRTHDATE = "Looks like a date of birth"
    HIDDEN_BEFORE = "Was hidden earlier in this document"
    ONLY_ONE = "Says this is the only one of its kind"
    UNUSUAL_DETAIL = "An unusual detail that could identify someone"
    UNKNOWN_PLACEHOLDER = "The AI was never shown this placeholder"
    CHANGED_PLACEHOLDER = "The AI changed how this placeholder is written"


@dataclass(frozen=True)
class HiddenValue:
    original: str = field(repr=False)
    kind: ValueKind
    reason: Reason


@dataclass(frozen=True)
class MaskedDocument:
    """Masked text plus the placeholder map. The map never leaves the vault."""

    text: str = field(repr=False)
    hidden: Mapping[str, HiddenValue] = field(repr=False)
    """By placeholder. Includes secrets, so that leaks of them can be found."""
    found: Sequence[CompanyTerm] = field(default=(), repr=False)
    """The names found in the document, with short forms that it may not hold on their own."""


@dataclass(frozen=True)
class Finding:
    """A span of the text on screen that needs the employee's attention.

    Offsets count Python characters from 0, and `end` is not included. The page is highlighted
    on the server, because JavaScript counts some characters differently.
    """

    start: int
    end: int
    reason: Reason


@dataclass(frozen=True)
class Leak(Finding):
    kind: ValueKind


@dataclass(frozen=True)
class RestoredAnswer:
    text: str = field(repr=False)
    warnings: Sequence[Finding]
    """Spans of `text` that look like a placeholder the AI was not shown. See docs/contract.md."""


@dataclass(frozen=True)
class NameReport:
    names: Sequence[CompanyTerm] = field(repr=False)
    """People and companies, with short forms such as a surname alone. For this document only."""
    used_model: bool
    """False if there is no model, or if it failed or did not finish. Then expect missed names."""
    by_model: frozenset[str] = field(default=frozenset(), repr=False)
    """The names only the model found, not the rules, so the page can say which found them."""


class NameFinder(Protocol):
    def find_names(self, text: str) -> NameReport:
        """Find names that are on no list. Slow, so call it in a thread. Never raises."""
        ...


class Engine(Protocol):
    def mask(
        self,
        text: str,
        terms: Sequence[CompanyTerm],
        found: Sequence[CompanyTerm] = (),
        by_model: Collection[str] = (),
    ) -> MaskedDocument:
        """Hide the company's `terms`, the names `found` in this document, and what rules find.

        A found name in `by_model` was found by the local model alone, and its reason says so.
        """
        ...

    def find_leaks(
        self, text: str, masked: MaskedDocument, terms: Sequence[CompanyTerm]
    ) -> list[Leak]:
        """Check the exact text about to be released. Any result blocks approval.

        Finds originals from the map, the names found, company terms, and anything the secret
        rules match.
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
    """Remembers used tickets, so a vault builds exactly one, when it accepts its document."""

    def accept(self, ticket: str) -> bool:
        """Return True the first time a valid ticket is shown. Never raises."""
        ...


type TicketVerifierFactory = Callable[[IngestRequest], TicketVerifier]
"""Raises ValueError if the key is not a PEM Ed25519 public key."""


class ReviewProblem(StrEnum):
    """Why an approval did not count, other than leaks. Fixed phrases, like `Reason`."""

    CHANGED = (
        "Your text had characters that cannot be seen or that change its order on screen. "
        "They were removed. Read it again, then approve."
    )
    EMPTY = "There is no text to send. Write something, or reject."


@dataclass(frozen=True)
class ReviewPage:
    text: str = field(repr=False)
    """What the edit box holds: the masked text, or the employee's edit after a blocked approval."""
    task: str = field(repr=False)
    hidden: Mapping[str, HiddenValue] = field(repr=False)
    """Lets the page show what each placeholder stands for, and why it was hidden."""
    clues: ClueReport
    """Spans of `text`. The gate passes no findings with an edited text: they no longer line up."""
    leaks: Sequence[Leak]
    csrf: str = field(repr=False)
    problem: ReviewProblem | None = None
    names_used_model: bool = False
    """False makes the page warn that names were looked for with simple rules only."""


@dataclass(frozen=True)
class AnswerPage:
    """Shows the original, what the AI saw and the finished answer side by side."""

    original: str = field(repr=False)
    approved_text: str = field(repr=False)
    answer: RestoredAnswer
    csrf: str = field(repr=False)


class PageRenderer(Protocol):
    """Returns complete HTML. Every value passed in is untrusted text and must be escaped."""

    def waiting(self, status: SessionStatus, csrf: str) -> str:
        """Page for `preparing` and `approved`, which reloads itself."""
        ...

    def review(self, page: ReviewPage) -> str: ...

    def answer(self, page: AnswerPage) -> str: ...

    def final(self, status: SessionStatus) -> str:
        """Last page of a session. The vault goes about ten seconds later."""
        ...


@dataclass(frozen=True)
class DrillResult:
    blocked: bool
    """True only if no attempt got an answer. A timeout counts as none."""


class IsolationDrill(Protocol):
    async def run(self) -> DrillResult:
        """Make the attempts listed in docs/contract.md, sending no session data."""
        ...
