from __future__ import annotations

import re
from array import array
from collections import deque
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from unicodedata import category, normalize

from contracts import ValueKind
from vault.engine._matches import Match, whole_word
from vault.engine._normalization import normalize_visible
from vault.interfaces import Reason

_SPACE = re.compile(r"\s+")


def _fold(text: str) -> str:
    return normalize("NFD", normalize("NFD", text).casefold())


def value_key(value: str, kind: ValueKind) -> str:
    value = normalize_visible(value)
    return value if kind == ValueKind.SECRET else _fold(" ".join(value.split()))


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

    def add(self, value: str, kind: ValueKind, reason: Reason) -> None:
        key = value_key(value, kind)
        if key:
            literals = self._exact if kind == ValueKind.SECRET else self._folded
            literals.setdefault(key, {}).setdefault(kind, reason)

    def find(self, text: str) -> Iterator[Match]:
        if not (self._exact or self._folded):
            return
        text = normalize_visible(text)
        for start, end, labels in _occurrences(text, self._exact):
            for kind, reason in labels.items():
                yield Match(start, end, kind, reason)
        if self._folded:
            folded, offsets = _fold_document(text)
            for start, end, labels in _occurrences(folded, self._folded):
                span = (start, end) if offsets is None else offsets.span(start, end)
                if span is not None and whole_word(text, *span):
                    for kind, reason in labels.items():
                        yield Match(*span, kind, reason)


def _occurrences(
    text: str, literals: Mapping[str, Mapping[ValueKind, Reason]]
) -> Iterator[tuple[int, int, Mapping[ValueKind, Reason]]]:
    small: dict[str, Mapping[ValueKind, Reason]] = {}
    for word, labels in literals.items():
        # str.find avoids building a huge trie for values such as private key blocks.
        if len(word) > 1024:
            for start in _long_occurrences(text, word):
                yield start, start + len(word), labels
        elif len(literals) == 1:
            start = text.find(word)
            while start != -1:
                yield start, start + len(word), labels
                start = text.find(word, start + 1)
        else:
            small[word] = labels
    if not small:
        return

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
            yield end - node.length, end, node.labels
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
