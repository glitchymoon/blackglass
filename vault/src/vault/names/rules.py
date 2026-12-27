"""Obvious names, found without a model, and the short forms people use for a name."""

import re
from collections.abc import Iterator, Sequence
from itertools import pairwise
from typing import Final, NamedTuple

from contracts import ValueKind
from vault.names.model import Found
from vault.names.words import (
    GENERIC,
    LEGAL_ENDINGS,
    PARTICLES,
    TITLES,
    TRADE_ENDINGS,
)

# Some letters have no form with their accent in one piece, so it follows them.
_LETTERS: Final = r"[^\W\d_][^\W\d_\u0300-\u036f]*(?:[\u0300-\u036f]+[^\W\d_]*)*"
_WORD: Final = re.compile(
    # "Raman's" is the name "Raman".
    rf"{_LETTERS}(?:(?!['\u2019]s\b)['\u2018\u2019\u02bc-]{_LETTERS})*"
)
_COMPANY_WORD: Final = re.compile(rf"{_WORD.pattern}|\d+")
# After one of these, even "Case" or "Case Manager" is somebody's name.
_PERSONAL_TITLES: Final = frozenset({"mr", "mrs", "ms", "miss", "dr"})
# What may stand between two words of one name.
_JOINT: Final = re.compile(r"\.?[ \t]{1,3}|[ \t]?&[ \t]?|\.")
# "Name: Ada Lovelace" and "Dear Ada". The label must start its line or table cell.
_LABEL: Final = re.compile(
    r"(?im)(?:^|\t)[ \t>*_-]{0,9}(?:dear|hi|hello|(?:name|signed|signed by|contact|attention|attn"
    r"|from|to|cc|bcc|witness|patient|tenant|landlord|guarantor|buyer|seller|claimant|defendant"
    r"|reference|referee|owner|author|(?:prepared|issued|reported|approved|written|checked) by)"
    r"[ \t*_]{0,4}:)[ \t*_]{0,4}"
)
_CHAT: Final = re.compile(
    r"(?m)^[ \t]{0,3}\[?\d{1,2}[:.]\d{2}(?:[:.]\d{2})?(?:[ \t]?[ap]m)?\]?[ \t-]{1,4}"
    r"([^\W\d_][^\n:]{0,40}):"
)
# "J. K. Okafor". At the start of a line, "A. Services" is a heading.
_INITIALS: Final = re.compile(
    r"(?<![\w.])(?<!^)(?:[^\W\d_a-z]\.[ ]?){1,4}(?=[^\W\d_a-z])([^\W\d_]{2,40})", re.MULTILINE
)
_MAX_WORDS: Final = 6


class Name(NamedTuple):
    value: str
    kind: ValueKind


class _Word(NamedTuple):
    start: int
    end: int
    key: str
    capital: bool


def _words(text: str, pattern: re.Pattern[str] = _WORD) -> list[_Word]:
    return [
        _Word(m.start(), m.end(), m[0].casefold(), m[0][0].isupper() or m[0].isdecimal())
        for m in pattern.finditer(text)
    ]


def find_by_rules(text: str) -> Iterator[Found]:
    """Names after a title or a label, before a company ending, and in front of a chat message."""
    words = _words(text)
    joined = [_joined(text, left, right) for left, right in pairwise(words)]
    labelled = {match.end() for match in _LABEL.finditer(text)}
    for index, word in enumerate(words):
        if word.key in TITLES and word.capital:
            if index < len(joined) and joined[index]:
                for found in _person(words, joined, index + 1):
                    yield found._replace(start=word.start)
        elif word.start in labelled:
            yield from _person(words, joined, index)
        if word.capital and word.key in LEGAL_ENDINGS | TRADE_ENDINGS:
            yield from _company(words, joined, index)
    for match in _INITIALS.finditer(text):
        if match[1].casefold() not in GENERIC:
            yield Found(*match.span(), ValueKind.PERSON)
    for match in _CHAT.finditer(text):
        yield Found(*match.span(1), ValueKind.PERSON)


def _joined(text: str, left: _Word, right: _Word) -> bool:
    if text[left.end] == "." and left.end - left.start > 1 and left.key not in TITLES:
        return False  # the end of a sentence, not "J." or "Dr."
    return _JOINT.fullmatch(text, left.end, right.start) is not None


def _person(words: Sequence[_Word], joined: Sequence[bool], first: int) -> Iterator[Found]:
    end = first
    while end < len(words) and end < first + _MAX_WORDS:
        word = words[end]
        if end > first and not joined[end - 1]:
            break
        if not word.capital and word.key not in PARTICLES:
            break
        end += 1
    while end > first and not words[end - 1].capital:
        end -= 1
    if end > first:
        yield Found(words[first].start, words[end - 1].end, ValueKind.PERSON)


def _company(words: Sequence[_Word], joined: Sequence[bool], last: int) -> Iterator[Found]:
    first = last
    while first > 0 and last - first < _MAX_WORDS and joined[first - 1]:
        if not words[first - 1].capital:
            break
        first -= 1
    while first < last and words[first].key in GENERIC:
        first += 1
    if first < last:
        yield Found(words[first].start, words[last].end, ValueKind.COMPANY)


def names(value: str, kind: ValueKind) -> Iterator[Name]:
    """The name in what was found, and its short forms: "Raman" for "Ms Priya Raman"."""
    if kind == ValueKind.COMPANY:
        yield from _company_names(value)
        return
    words = _words(value)
    roles = GENERIC
    if words and words[0].key in _PERSONAL_TITLES:
        roles = frozenset[str]()
    # One find can hold two people, as in "Mr and Mrs Ito" or "Faith and Will".
    people: list[list[_Word]] = [[]]
    for word in words:
        if word.key in ("and", "or"):
            people.append([])
        elif people[-1] or word.key not in TITLES:
            people[-1].append(word)
    for person in people:
        if all(word.key in roles | TITLES for word in person):
            continue
        yield Name(value[person[0].start : person[-1].end], kind)
        for word in person:
            # In lower case, as in "old wu", there is no telling which word is the name.
            if (
                word.capital
                and word.end - word.start > 1
                and word.key not in roles | TITLES | PARTICLES
            ):
                yield Name(value[word.start : word.end], kind)


def _company_names(value: str) -> Iterator[Name]:
    words = _words(value, _COMPANY_WORD)
    telling = [word for word in words if word.key not in GENERIC]
    if not telling or (len(telling) == 1 and telling[0].key in LEGAL_ENDINGS | TRADE_ENDINGS):
        return  # "the Customer", or "the Group"
    yield Name(value.strip(), ValueKind.COMPANY)
    first, last = 0, len(words)
    if words[0].key == "the":
        first = 1
    for endings in (LEGAL_ENDINGS, TRADE_ENDINGS):
        while last - first > 1 and words[last - 1].key in endings | {"and"}:
            last -= 1
        kept = words[first:last]
        if value[kept[0].start : kept[-1].end].isdecimal() and kept[0].end - kept[0].start < 3:
            continue  # "3" for "3 Partners" would hide every 3
        if any(
            word.capital and word.key not in GENERIC | PARTICLES | LEGAL_ENDINGS | TRADE_ENDINGS
            for word in kept
        ):
            yield Name(value[kept[0].start : kept[-1].end], ValueKind.COMPANY)
