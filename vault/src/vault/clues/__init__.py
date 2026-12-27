"""The clue check: fixed phrase rules, plus whatever a model on this machine adds to them.

Nothing here logs, because every value in reach comes from the document.
"""

import asyncio
import re
from bisect import bisect_right
from collections.abc import Iterator
from itertools import islice

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from contracts import PLACEHOLDER_PATTERN
from vault.clues.model import ask_model, without_markers
from vault.clues.rules import find_by_rules
from vault.interfaces import ClueReport, Finding, Reason

__all__ = ["ClueSettings", "LocalClueFinder"]

_MAX_FINDINGS = 50
_MAX_QUOTE_CHARS = 150
# Small enough that a slow machine finishes some pieces of a long document in time.
_PIECE_CHARS = 2_000


class ClueSettings(BaseSettings):
    """Where the model listens on this machine. The host cannot be changed."""

    model_config = SettingsConfigDict(
        env_prefix="VAULT_CLUE_",
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,
    )

    port: int = Field(default=8080, ge=1, le=65535)
    model: str = "qwen3.5-4b"
    # Seconds for the model. The whole check has 45.
    time_limit: float = Field(default=40, gt=0, le=40)


class LocalClueFinder:
    """Satisfies `ClueFinder`. The model can only add to what the rules find."""

    def __init__(self, settings: ClueSettings) -> None:
        self._settings = settings

    async def find_clues(self, masked_text: str) -> ClueReport:
        findings: list[Finding] = []
        for finding in islice(find_by_rules(masked_text), _MAX_FINDINGS):
            _add(findings, finding)
        complete = True
        try:
            async with asyncio.timeout(self._settings.time_limit) as limit:
                text = _Collapsed(masked_text)
                for start, end in _split(text.text):
                    piece = text.text[start:end]
                    try:
                        quotes = await ask_model(self._settings.port, self._settings.model, piece)
                    except Exception:
                        # One bad answer should not cost the later pieces their check.
                        complete = False
                        continue
                    for finding in text.locate(start, end, quotes):
                        _add(findings, finding)
                    if (deadline := limit.when()) and asyncio.get_running_loop().time() > deadline:
                        raise TimeoutError
        except TimeoutError:
            complete = False
        return ClueReport(sorted(findings, key=lambda finding: finding.start), used_model=complete)


def _split(text: str) -> Iterator[tuple[int, int]]:
    """Cut at a line break or a space where there is one.

    Pieces overlap by the longest quote, so that no clue is cut in two.
    """
    start = 0
    while start < len(text):
        end = start + _PIECE_CHARS
        if end < len(text):
            earliest = start + _PIECE_CHARS // 2
            cut = text.rfind("\n", earliest, end)
            if cut < 0:
                cut = text.rfind(" ", earliest, end)
            if cut >= 0:
                end = cut + 1
        yield start, min(end, len(text))
        if end >= len(text):
            return
        start = end - _MAX_QUOTE_CHARS


class _Collapsed:
    """The document with every run of white space as one character.

    Otherwise a long run could keep the two halves of a clue out of any one piece.
    """

    def __init__(self, original: str) -> None:
        kept: list[str] = []
        # Where each stretch after a shortened run starts, here and in the original.
        self._starts, self._origins = [0], [0]
        length = done = 0
        for run in re.finditer(r"\s{2,}", original):
            kept += [original[done : run.start()], "\n" if "\n" in run[0] else " "]
            length += run.start() - done + 1
            done = run.end()
            self._starts.append(length)
            self._origins.append(done)
        self.text = "".join([*kept, original[done:]])
        self._plain = _spaced(self.text)
        self._bare = PLACEHOLDER_PATTERN.sub(lambda match: " " * len(match[0]), self.text)

    def locate(self, start: int, end: int, quotes: list[tuple[str, Reason]]) -> Iterator[Finding]:
        """Every place in this piece where a quote really occurs. Only white space may differ."""
        for quote, reason in quotes:
            wanted = " ".join(without_markers(quote).split())
            if not wanted or len(quote) > _MAX_QUOTE_CHARS:
                continue
            # Not a regular expression: `re` would remember the quote after the session.
            first = self._plain.find(wanted, start, end)
            while first >= 0:
                last = first + len(wanted)
                if self._whole_words(first, last) and re.search(r"\w", self._bare[first:last]):
                    yield Finding(self._origin(first), self._origin(last - 1) + 1, reason)
                first = self._plain.find(wanted, last, end)

    def _whole_words(self, *edges: int) -> bool:
        """Whether no word is cut, so that a short quote does not mark the inside of longer ones."""
        return not any(re.match(r"\w\w", self.text[edge - 1 : edge + 1]) for edge in edges if edge)

    def _origin(self, position: int) -> int:
        stretch = bisect_right(self._starts, position) - 1
        return self._origins[stretch] + position - self._starts[stretch]


def _spaced(text: str) -> str:
    """The text as the model saw it, with every line break or tab as a space. Offsets stay."""
    return re.sub(r"\s", " ", without_markers(text))


def _add(findings: list[Finding], new: Finding) -> None:
    """Add within the limit. A finding that overlaps others joins them, keeping their reason."""
    overlapping = [old for old in findings if old.start < new.end and new.start < old.end]
    if overlapping:
        joined = [*overlapping, new]
        for old in overlapping:
            findings.remove(old)
        findings.append(
            Finding(
                min(finding.start for finding in joined),
                max(finding.end for finding in joined),
                overlapping[0].reason,
            )
        )
    elif len(findings) < _MAX_FINDINGS:
        findings.append(new)
