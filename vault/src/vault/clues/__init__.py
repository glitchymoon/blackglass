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
from vault.clues.model import ask_model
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
            async with asyncio.timeout(self._settings.time_limit):
                for offset, piece in _split(masked_text):
                    try:
                        quotes = await ask_model(self._settings.port, self._settings.model, piece)
                    except Exception:
                        # One bad answer should not cost the later pieces their check.
                        complete = False
                        continue
                    for finding in _locate(offset, piece, quotes):
                        _add(findings, finding)
        except TimeoutError:
            complete = False
        return ClueReport(sorted(findings, key=lambda finding: finding.start), used_model=complete)


def _split(text: str) -> Iterator[tuple[int, str]]:
    """Cut at a line break or a space where there is one, and give each piece its offset."""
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
        yield start, text[start:end]
        start = end


def _locate(offset: int, piece: str, quotes: list[tuple[str, Reason]]) -> Iterator[Finding]:
    """Every place a quote really occurs. Line breaks may differ, nothing else."""
    bare = PLACEHOLDER_PATTERN.sub(lambda match: " " * len(match[0]), piece)
    for quote, reason in quotes:
        words = quote.split()
        if not words or len(quote) > _MAX_QUOTE_CHARS:
            continue
        pattern = r"\s+".join(map(re.escape, words))
        # Whole words only, so that a short quote does not light up the inside of longer ones.
        if re.match(r"\w", words[0]):
            pattern = rf"(?<!\w){pattern}"
        if re.search(r"\w\Z", words[-1]):
            pattern = rf"{pattern}(?!\w)"
        for match in re.finditer(pattern, piece):
            if any(character.isalnum() for character in bare[match.start() : match.end()]):
                yield Finding(offset + match.start(), offset + match.end(), reason)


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
