from __future__ import annotations

import re
from array import array
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from unicodedata import category, normalize

from contracts import ValueKind
from vault.engine._matches import Match, whole_word
from vault.engine._normalization import WithoutMarkdown, normalize_visible
from vault.interfaces import Reason
from vault.names.words import EVERYDAY, GENERIC

_SPACE = re.compile(r"\s+")
# Shorter secrets, such as a one-letter value after "key:", count only as whole words.
_SHORT_SECRET = 4
# Cyrillic, Greek and Turkish letters that look like Latin ones, after case folding.
_LOOKALIKES = str.maketrans(
    "\u0430\u0432\u0435\u043a\u043c\u043d\u043e\u0440\u0441\u0442\u0443\u0445"
    "\u0455\u0456\u0458\u04bb\u0501\u051b\u051d"
    "\u03b1\u03b2\u03b5\u03b6\u03b7\u03b9\u03ba\u03bc\u03bd\u03bf\u03c1\u03c4\u03c5\u03c7\u0131"
    "\u03f2\u1d00\u0299\u1d04\u1d05\u1d07\ua730\u0262\u029c\u026a\u1d0a\u1d0b\u029f\u1d0d\u0274"
    "\u1d0f\u1d18\u0280\ua731\u1d1b\u1d1c\u1d20\u1d21\u028f\u1d22",
    "abekmhopctyxsijhdqwabezhikmnoptyxicabcdefghijklmnoprstuvwyz",
)
# The same letters without case folding, for secrets, where case matters.
_CASED_LOOKALIKES = {
    ord(form): plain
    for letter, latin in _LOOKALIKES.items()
    for form, plain in (
        (chr(letter), chr(latin)),
        (chr(letter).upper(), chr(latin).upper()),
    )
    if len(form) == 1 and not form.isascii()
}


def plain_letters(text: str) -> str:
    """The text with its look-alike letters as Latin ones. Its length stays the same."""
    return text if text.isascii() else text.translate(_CASED_LOOKALIKES)


def _fold(text: str) -> str:
    return normalize("NFD", normalize("NFD", text).casefold()).translate(_LOOKALIKES)


def value_key(value: str, kind: ValueKind) -> str:
    value = normalize_visible(value)
    if kind == ValueKind.SECRET:
        return plain_letters(value)
    return _fold(" ".join(WithoutMarkdown(value).text.replace("_", " ").split()))


@dataclass(slots=True)
class _Offsets:
    starts: array[int] = field(default_factory=lambda: array("I"))
    ends: array[int] = field(default_factory=lambda: array("I"))

    def append(self, start: int, end: int, count: int) -> None:
        self.starts.extend([start] * count)
        self.ends.extend([end] * count)

    def span(self, start: int, end: int) -> tuple[int, int] | None:
        # Do not match a fragment of a character expanded by casefolding or decomposition.
        if start and self.starts[start] == self.starts[start - 1]:
            return None
        if end < len(self.starts) and self.starts[end] == self.starts[end - 1]:
            return None
        return self.starts[start], self.ends[end - 1]


def _fold_document(text: str) -> tuple[str, _Offsets | None]:
    if text.isascii():
        folded = _SPACE.sub(" ", text.lower())
        if len(folded) == len(text):
            return folded, None

    offsets = _Offsets()
    chunks: list[str] = []
    end = 0
    while end < len(text):
        start = end
        end += 1
        if text[start].isspace():
            while end < len(text) and text[end].isspace():
                end += 1
            chunk = " "
        else:
            while end < len(text) and category(text[end]).startswith("M"):
                end += 1
            chunk = _fold(text[start:end])
        chunks.append(chunk)
        offsets.append(start, end, len(chunk))
    return "".join(chunks), offsets


@dataclass(slots=True)
class _Node:
    edges: dict[str, int] = field(default_factory=dict[str, int])
    fail: int = 0
    suffix: int = 0
    length: int = 0
    labels: Mapping[ValueKind, Reason] = field(default_factory=dict[ValueKind, Reason])


class Literals:
    def __init__(self) -> None:
        self._folded: dict[str, dict[ValueKind, Reason]] = {}
        self._exact: dict[str, dict[ValueKind, Reason]] = {}
        self._any_case: set[str] = set()

    def add(self, value: str, kind: ValueKind, reason: Reason, *, found: bool = False) -> None:
        """Add a value to look for. A `found` one may be a guess, so "Will" does not hide "will"."""
        key = value_key(value, kind)
        if key:
            if not found or key not in EVERYDAY | GENERIC or value.islower():
                self._any_case.add(key)
            literals = self._exact if kind == ValueKind.SECRET else self._folded
            literals.setdefault(key, {}).setdefault(kind, reason)

    def names(self, text: str) -> Iterator[Match]:
        """Every listed or hidden value in the text, except secrets."""
        if not self._folded:
            return
        text = normalize_visible(text).replace("_", " ")
        folded, offsets = _fold_document(text)

        def original(start: int, end: int) -> tuple[int, int] | None:
            return (start, end) if offsets is None else offsets.span(start, end)

        def accept(start: int, end: int) -> bool:
            span = original(start, end)
            return (
                span is not None
                and whole_word(text, *span)
                and (folded[start:end] in self._any_case or not text[slice(*span)].islower())
            )

        for found in _occurrences(folded, self._folded, accept):
            for start, end, labels in found:
                if span := original(start, end):
                    for kind, reason in labels.items():
                        yield Match(*span, kind, reason)

    def secrets(self, text: str) -> Iterator[Match]:
        if not self._exact:
            return
        text = plain_letters(normalize_visible(text))

        def accept(start: int, end: int) -> bool:
            return end - start >= _SHORT_SECRET or (
                any(map(str.isalnum, text[start:end])) and whole_word(text, start, end)
            )

        # Join overlaps at once: a hostile document can hold one at every character.
        for found in _occurrences(text, self._exact, accept):
            joined: Match | None = None
            for start, end, labels in found:
                if joined is not None and start < joined.end:
                    start = min(start, joined.start)
                elif joined is not None:
                    yield joined
                joined = Match(start, end, ValueKind.SECRET, labels[ValueKind.SECRET])
            if joined is not None:
                yield joined


type _Labels = Mapping[ValueKind, Reason]


def _occurrences(
    text: str,
    literals: Mapping[str, _Labels],
    accept: Callable[[int, int], bool],
) -> Iterator[Iterator[tuple[int, int, _Labels]]]:
    """The accepted occurrences, in groups that are each in reading order."""
    small: dict[str, _Labels] = {}
    for word, labels in literals.items():
        # str.find avoids building a huge trie for values such as private key blocks.
        if len(word) > 1024 or len(literals) == 1:
            yield _occurrences_of(text, word, labels, accept)
        else:
            small[word] = labels
    if small:
        yield _small_occurrences(text, small, accept)


def _occurrences_of(
    text: str, word: str, labels: _Labels, accept: Callable[[int, int], bool]
) -> Iterator[tuple[int, int, _Labels]]:
    starts = _long_occurrences(text, word) if len(word) > 1024 else _short_occurrences(text, word)
    for start in starts:
        if accept(start, start + len(word)):
            yield start, start + len(word), labels


def _short_occurrences(text: str, word: str) -> Iterator[int]:
    start = text.find(word)
    while start != -1:
        yield start
        start = text.find(word, start + 1)


def _small_occurrences(
    text: str, small: Mapping[str, _Labels], accept: Callable[[int, int], bool]
) -> Iterator[tuple[int, int, _Labels]]:
    """Of the occurrences that end together, only the longest."""
    # Aho-Corasick finds overlapping literals without rescanning the text for every value.
    nodes = [_Node()]
    for word, labels in small.items():
        index = 0
        for character in word:
            child = nodes[index].edges.get(character)
            if child is None:
                child = len(nodes)
                nodes[index].edges[character] = child
                nodes.append(_Node())
            index = child
        nodes[index].length = len(word)
        nodes[index].labels = labels

    queue = deque(nodes[0].edges.values())
    while queue:
        current = queue.popleft()
        for character, child in nodes[current].edges.items():
            fail = nodes[current].fail
            while fail and character not in nodes[fail].edges:
                fail = nodes[fail].fail
            fail = nodes[fail].edges.get(character, 0)
            nodes[child].fail = fail
            nodes[child].suffix = fail if nodes[fail].labels else nodes[fail].suffix
            queue.append(child)

    index = 0
    for end, character in enumerate(text, 1):
        while index and character not in nodes[index].edges:
            index = nodes[index].fail
        index = nodes[index].edges.get(character, 0)
        match = index if nodes[index].labels else nodes[index].suffix
        while match:
            node = nodes[match]
            if accept(end - node.length, end):
                yield end - node.length, end, node.labels
                break
            match = node.suffix


def _long_occurrences(text: str, word: str) -> Iterator[int]:
    first = text.find(word)
    if first == -1:
        return
    yield first
    if first + len(word) == len(text):
        return

    # Reuse the matching prefix after an occurrence, even for overlapping copies.
    prefixes = array("I", [0]) * len(word)
    length = 0
    for end in range(1, len(word)):
        while length and word[end] != word[length]:
            length = prefixes[length - 1]
        if word[end] == word[length]:
            length += 1
        prefixes[end] = length

    length = prefixes[-1]
    for end in range(first + len(word), len(text)):
        while length and text[end] != word[length]:
            length = prefixes[length - 1]
        if text[end] == word[length]:
            length += 1
        if length == len(word):
            yield end - length + 1
            length = prefixes[length - 1]
