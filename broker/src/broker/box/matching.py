"""Picks the file a description means, by the words it shares with each file name."""

import re
import unicodedata
from collections.abc import Sequence
from pathlib import PurePosixPath
from typing import Final

# Words that say nothing about which file is meant. "latest" is here because dates are not
# compared, and "client" so that "the latest client contract" means the one contract.
_GRAMMAR: Final = """
    a about an and are at by can could for from i in is it its me my of on or our please s
    that the their these this those to us we with you your
"""
_REQUEST: Final = "fetch find get give need open read review show summarise summarize want"
_VAGUE: Final = "client copy current latest newest recent"
_FILE_TALK: Final = "doc docs document documents file files text"
# One description must not test a long list of names at once.
_MAX_EXTRA_WORDS: Final = 12
_COMMON_WORDS: Final = frozenset(f"{_GRAMMAR} {_REQUEST} {_VAGUE} {_FILE_TALK}".split())


def _words(text: str) -> set[str]:
    # macOS can upload names with decomposed accents, which would otherwise split a word.
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return set(re.findall(r"[^\W_]+", normalized)) - _COMMON_WORDS


def best_match(description: str, names: Sequence[str]) -> int | None:
    """Return the index of the one name sharing the most words, or None if none or several do.

    One side's words must all be on the other: "Globex contract" must not find "Acme contract".
    A description with many words that the name lacks does not match it either.
    """
    wanted = _words(description)
    scores: list[int] = []
    for name in names:
        words = _words(PurePosixPath(name).stem)
        shared = wanted & words
        fits = shared in (wanted, words) and len(wanted - words) <= _MAX_EXTRA_WORDS
        scores.append(len(shared) if fits else 0)
    best = max(scores, default=0)
    if best == 0 or scores.count(best) != 1:
        return None
    return scores.index(best)
