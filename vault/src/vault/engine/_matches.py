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


def _word(character: str) -> bool:
    return character == "_" or character.isalnum() or category(character).startswith("M")


def whole_word(text: str, start: int, end: int) -> bool:
    return (start == 0 or not _word(text[start - 1])) and (end == len(text) or not _word(text[end]))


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


def select(text: str, placeholders: Placeholders, matches: Iterable[Match]) -> Iterator[Match]:
    ranked = sorted(
        (match for match in matches if not placeholders.inside(match)),
        key=lambda match: (match.kind != ValueKind.SECRET, match.start - match.end, match.start),
    )
    occupied = bytearray(len(text))
    selected: list[Match] = []
    for match in ranked:
        if occupied.find(b"\x01", match.start, match.end) == -1:
            occupied[match.start : match.end] = b"\x01" * (match.end - match.start)
            selected.append(match)
    yield from sorted(selected, key=lambda match: match.start)
