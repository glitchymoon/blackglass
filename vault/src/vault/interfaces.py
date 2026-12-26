"""Seams between the parts of the vault, so each part can be built and tested alone."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from contracts import CompanyTerm, ValueKind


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
        """Check the exact text about to be released. Any result blocks approval."""
        ...

    def restore(self, answer: str, masked: MaskedDocument) -> str:
        """Put originals back. Secrets and unknown placeholders stay as they are."""
        ...


class ClueFinder(Protocol):
    async def find_clues(self, masked_text: str) -> list[Finding]:
        """Flag phrases that identify a client without naming them. Advice only: never raises."""
        ...
