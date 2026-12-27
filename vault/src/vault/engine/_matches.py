import re
from bisect import bisect_right
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from unicodedata import category

from contracts import PLACEHOLDER_PATTERN, ValueKind
from vault.interfaces import Reason


@dataclass(frozen=True, slots=True)
class Match:
    start: int
    end: int
    kind: ValueKind
    reason: Reason


# Thai, Lao, Burmese, Khmer, Japanese, Chinese and Korean attach words without a space, so
# these letters never make another word longer.
_UNSPACED = (
    "\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff"
    "\uac00-\ud7af\uf900-\ufaff\U00020000-\U0003ffff"
)
_UNSPACED_LETTER = re.compile(f"[{_UNSPACED}]")
# A letter or digit that makes a word longer. An underscore does not: `_name_` is formatting.
WORD = rf"[^\W_{_UNSPACED}]"


def in_word(character: str) -> bool:
    return (
        character.isalnum() or category(character).startswith("M")
    ) and not _UNSPACED_LETTER.match(character)


def _joined(inner: str, outer: str) -> bool:
    # Arabic, Hebrew and Hindi letters attach to a Latin name without becoming part of it.
    return in_word(outer) and (category(inner) == "Lo") == (category(outer) == "Lo")


def whole_word(text: str, start: int, end: int) -> bool:
    return (start == 0 or not _joined(text[start], text[start - 1])) and (
        end == len(text) or not _joined(text[end - 1], text[end])
    )


class Placeholders:
    def __init__(self, text: str) -> None:
        self.names: set[str] = set()
        self._starts: list[int] = []
        self._ends: list[int] = []
        for found in PLACEHOLDER_PATTERN.finditer(text):
            self.names.add(found[0])
            if self._ends and self._ends[-1] == found.start():
                self._ends[-1] = found.end()
            else:
                self._starts.append(found.start())
                self._ends.append(found.end())

    def inside(self, match: Match) -> bool:
        # A real value can contain brackets or even a literal placeholder.
        index = bisect_right(self._starts, match.start) - 1
        return index >= 0 and match.end <= self._ends[index]

    def spans(self) -> Iterator[tuple[int, int]]:
        return zip(self._starts, self._ends, strict=True)


def select(text: str, placeholders: Placeholders, matches: Iterable[Match]) -> list[Match]:
    """Matches that do not overlap, in reading order, and that together cover every match."""
    secrets: list[Match] = []
    others: list[Match] = []
    for match in matches:
        if not placeholders.inside(match):
            (secrets if match.kind == ValueKind.SECRET else others).append(match)

    taken = bytearray(len(text))
    selected: list[Match] = []
    for match in sorted(secrets, key=lambda match: (match.start - match.end, match.start)):
        for start, end in _free(taken, match):
            selected.append(Match(start, end, match.kind, match.reason))
            taken[start:end] = b"\x01" * (end - start)
    for match in _join(others):
        for start, end in _free(taken, match):
            # Beside a secret, only the words of what is left need a placeholder.
            whole = (start, end) == (match.start, match.end)
            while not whole and start < end and not text[start].isalnum():
                start += 1
            while not whole and start < end and not text[end - 1].isalnum():
                end -= 1
            if start < end:
                selected.append(Match(start, end, match.kind, match.reason))
    return sorted(selected, key=lambda match: match.start)


def _free(taken: bytearray, match: Match) -> list[tuple[int, int]]:
    if taken.find(1, match.start, match.end) == -1:
        return [(match.start, match.end)]
    free: list[tuple[int, int]] = []
    start = taken.find(0, match.start, match.end)
    while start != -1:
        end = taken.find(1, start, match.end)
        end = match.end if end == -1 else end
        free.append((start, end))
        start = taken.find(0, end, match.end)
    return free


def _join(matches: list[Match]) -> Iterator[Match]:
    longest = None
    start = end = 0
    for match in sorted(matches, key=lambda match: (match.start, match.start - match.end)):
        if longest is None or match.start >= end:
            if longest is not None:
                yield Match(start, end, longest.kind, longest.reason)
            longest, start, end = match, match.start, match.end
            continue
        end = max(end, match.end)
        if match.end - match.start > longest.end - longest.start:
            longest = match
    if longest is not None:
        yield Match(start, end, longest.kind, longest.reason)
