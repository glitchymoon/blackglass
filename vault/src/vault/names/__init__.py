"""Finds the names of people and companies that no list has told the vault about.

Nothing here logs document text, because every value in reach comes from the document.
"""

import logging
import re
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Final
from unicodedata import normalize

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from contracts import CompanyTerm
from vault.interfaces import NameReport
from vault.names.model import Found, NameModel
from vault.names.rules import Name, find_by_rules, names

__all__ = ["LocalNameFinder", "NameSettings"]

# A few capitals with a full stop each, right before the place where the search ends.
_INITIALS: Final = re.compile(r"(?<!\w)(?:[^\W\d_a-z]\.[ \t]?){1,4}\Z")
_INITIALS_CHARS: Final = 12

logger = logging.getLogger(__name__)


class NameSettings(BaseSettings):
    """Where the model is. Without one, only the rules look for names, and the page says so."""

    model_config = SettingsConfigDict(
        env_prefix="VAULT_NAMES_",
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,
    )

    model_folder: Path | None = None
    threads: int = Field(default=2, ge=1, le=16)
    # Seconds for the model. A page takes well under one, so this is for very long documents.
    time_limit: float = Field(default=60, gt=0, le=300)


class LocalNameFinder:
    """Satisfies `NameFinder`. The model and the rules can only add to each other."""

    def __init__(self, settings: NameSettings) -> None:
        self._settings = settings

    def find_names(self, text: str) -> NameReport:
        # Only names are returned, not places. In one piece, an accent cannot be cut off its letter.
        text = normalize("NFC", text)
        by_rules = _read(text, find_by_rules(text))
        found = set(by_rules)
        complete = False
        try:
            if self._settings.model_folder is not None:
                model = NameModel(self._settings.model_folder, self._settings.threads)
                deadline = time.monotonic() + self._settings.time_limit
                complete = True
                for chunk in model.find(text):
                    found |= _read(text, chunk)
                    if time.monotonic() > deadline:
                        complete = False
                        break
        except Exception as error:
            # Only the type: the message may hold document text.
            logger.error("The name model failed: %s", type(error).__name__)
            complete = False
        # A fixed order, so that the same document always gives the same placeholders.
        terms = [CompanyTerm(value=name.value, kind=name.kind) for name in sorted(found)]
        by_model = frozenset(name.value for name in found - by_rules)
        return NameReport(terms, complete, by_model)


def _read(text: str, found: Iterable[Found]) -> set[Name]:
    return {
        name
        for start, end, kind in found
        for name in names(text[_with_initials(text, start) : end], kind)
    }


def _with_initials(text: str, start: int) -> int:
    """Where the name starts if the "R." of "R. Iyer" was left out."""
    before = _INITIALS.search(text, max(0, start - _INITIALS_CHARS), start)
    return before.start() if before else start
