"""The clue check: fixed phrase rules, plus whatever a model on this machine adds to them.

Nothing here logs, because every value in reach comes from the document.
"""

import asyncio
import re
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
                for start, end in _split(masked_text):
                    piece = masked_text[start:end]
                    try:
                        quotes = await ask_model(self._settings.port, self._settings.model, piece)
                    except Exception:
                        # One bad answer should not cost the later pieces their check.
                        complete = False
                        continue
                    for finding in _locate(masked_text, start, end, quotes):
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


def _locate(text: str, start: int, end: int, quotes: list[tuple[str, Reason]]) -> Iterator[Finding]:
    """Every place in this piece where a quote really occurs. Only line breaks may differ."""
    piece = without_markers(text[start:end])
    bare = PLACEHOLDER_PATTERN.sub(lambda match: " " * len(match[0]), piece)
    for quote, reason in quotes:
        words = without_markers(quote).split()
        if not words or len(quote) > _MAX_QUOTE_CHARS:
            continue
        for match in re.finditer(r"\s+".join(map(re.escape, words)), piece):
            found = Finding(start + match.start(), start + match.end(), reason)
            if _whole_words(text, found) and re.search(r"\w", bare[slice(*match.span())]):
                yield found


def _whole_words(text: str, found: Finding) -> bool:
    """Whether no word is cut, so that a short quote does not mark the inside of longer ones."""
    edges = (edge for edge in (found.start, found.end) if edge)
    return not any(re.match(r"\w\w", text[edge - 1 : edge + 1]) for edge in edges)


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
