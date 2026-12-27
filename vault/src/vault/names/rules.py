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
_WORD: Final = re.compile(rf"{_LETTERS}(?:['\u2018\u2019\u02bc-]{_LETTERS})*")
_POSSESSIVE: Final = re.compile(r"['\u2018\u2019\u02bc][sS]\Z")
_YEAR: Final = re.compile(r"(?:19|20)\d\d")
_COMPANY_WORD: Final = re.compile(rf"{_WORD.pattern}|\d+")
# After one of these, even "Case" or "Judge" is somebody's name.
_PERSONAL_TITLES: Final = frozenset({"mr", "mrs", "ms", "miss", "dr", "prof", "professor"})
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
    """In lower case, and "raman" for "Raman's"."""
    capital: bool
    bare_end: int
    """Where the word ends without its "'s"."""


def _words(text: str, pattern: re.Pattern[str] = _WORD) -> list[_Word]:
    words: list[_Word] = []
    for match in pattern.finditer(text):
        bare = _POSSESSIVE.sub("", match[0])
        capital = bare[0].isupper() or bare.isdecimal()
        words.append(_Word(*match.span(), bare.casefold(), capital, match.start() + len(bare)))
    return words


def find_by_rules(text: str) -> Iterator[Found]:
    """Names after a title or a label, before a company ending, and in front of a chat message."""
    words = _words(text)
    joined = [_joined(text, left, right) for left, right in pairwise(words)]
    labelled = {match.end() for match in _LABEL.finditer(text)}
    for index, word in enumerate(words):
        if word.key in TITLES and word.capital and word.bare_end == word.end:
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
        if word.bare_end < word.end:
            break  # what follows "Raman's" is not her name
    while end > first and not words[end - 1].capital:
        end -= 1
    if end > first:
        yield Found(words[first].start, words[end - 1].bare_end, ValueKind.PERSON)


def _company(words: Sequence[_Word], joined: Sequence[bool], last: int) -> Iterator[Found]:
    first = last
    while first > 0 and last - first < _MAX_WORDS and joined[first - 1]:
        if not words[first - 1].capital:
            break
        first -= 1
    while first < last and words[first].key in GENERIC:
        first += 1
    if first < last:
        yield Found(words[first].start, words[last].bare_end, ValueKind.COMPANY)


def names(value: str, kind: ValueKind) -> Iterator[Name]:
    """The name in what was found, and its short forms: "Raman" for "Ms Priya Raman"."""
    if kind == ValueKind.COMPANY:
        yield from _company_names(value)
        return
    words = _words(value)
    titled = _titled(value, words)
    # One find can hold two people, as in "Mr and Mrs Ito" or "Faith and Will".
    people: list[list[_Word]] = [[]]
    for word in words:
        if word.key in ("and", "or"):
            people.append([])
        elif people[-1] or word is titled or word.key not in TITLES:
            people[-1].append(word)
    for person in people:
        telling = [word for word in person if word is titled or word.key not in GENERIC | TITLES]
        if not telling:
            continue
        yield Name(value[person[0].start : person[-1].bare_end], kind)
        for word in telling:
            # In lower case, as in "old wu", there is no telling which word is the name.
            if word.capital and word.bare_end - word.start > 1 and word.key not in PARTICLES:
                yield Name(value[word.start : word.bare_end], kind)


def _titled(value: str, words: Sequence[_Word]) -> _Word | None:
    """The word right after "Mr" and the like, which is a name even if it is also a role."""
    if len(words) < 2 or words[0].key not in _PERSONAL_TITLES or words[1].key in ("and", "or"):
        return None
    title, word = words[0], words[1]
    if value[title.start : title.end] == "MS" and not value[word.start : word.end].isupper():
        return None  # "MS Office"
    if word.key in TITLES and len(words) > 2:
        return None  # "Prof Dr Ito"
    return word


def _company_names(value: str) -> Iterator[Name]:
    words = _words(value, _COMPANY_WORD)
    telling = [word for word in words if word.key not in GENERIC]
    if all(word.key.isdecimal() for word in telling) and words[-1].key.isdecimal():
        return  # "Board 2", but not "365 Finance"
    if not telling or (len(telling) == 1 and telling[0].key in LEGAL_ENDINGS | TRADE_ENDINGS):
        return  # "the Customer", or "the Group"
    last_word = words[-1]
    if last_word.key in LEGAL_ENDINGS | TRADE_ENDINGS:
        value = value[: last_word.bare_end]
    yield Name(value.strip(), ValueKind.COMPANY)
    for word, following in pairwise(words):
        if word.bare_end < word.end:
            # "Raman's Orbex Ltd" can be Raman's company, called Orbex.
            yield from _company_names(value[following.start :])
            break
    first, last = 0, len(words)
    if words[0].key == "the":
        first = 1
    for endings in (LEGAL_ENDINGS, TRADE_ENDINGS):
        while last - first > 1 and words[last - 1].key in endings | {"and"}:
            last -= 1
        kept = words[first:last]
        short = value[kept[0].start : kept[-1].end]
        if short.isdecimal() and (len(short) < 3 or _YEAR.fullmatch(short)):
            continue  # it would hide every 3, or every 2024
        if any(
            word.capital and word.key not in GENERIC | PARTICLES | LEGAL_ENDINGS | TRADE_ENDINGS
            for word in kept
        ):
            yield Name(short, ValueKind.COMPANY)
