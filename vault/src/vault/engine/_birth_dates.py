"""Dates of birth. Other dates stay readable, because an AI tool needs most of them."""

import re
from collections.abc import Iterator
from typing import Final

from contracts import ValueKind
from vault.engine._matches import WORD, Match
from vault.interfaces import Reason

_LABEL: Final = (
    rf"(?<!{WORD})(?:born|d\.?[ ]?o\.?[ ]?b\b\.?|dates?[ _-]of[ _-]birth|birth[ _-]?(?:date|day)s?)"
    rf"(?!{WORD}|_\d)"  # our own placeholder is no label
)
_MONTH: Final = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b"
    r"(?:\.(?=[ ,]{0,2}['\u2019]?\d))?"  # not the end of a sentence
)
_DAY: Final = r"\d{1,2}(?:st|nd|rd|th)?"
_GAP: Final = r"[\s,./\u2010-\u2015-]{1,3}"
_YEAR: Final = r"(?:(?:19|20)\d\d|['\u2019]?\d\d)"
_DATE: Final = (
    r"(?<![\d.])(?:"
    r"\d{4}[ ]?[/.\u2010-\u2015-][ ]?\d{1,2}[ ]?[/.\u2010-\u2015-][ ]?\d{1,2}"
    r"|\d{1,2}[ ]?[/.\u2010-\u2015-][ ]?\d{1,2}[ ]?[/.\u2010-\u2015-][ ]?(?:\d{4}|\d\d)"
    rf"|\d{{1,2}}[ ]\d{{1,2}}[ ]\d{{4}}|{_DAY}(?:{_GAP}|[ ]of[ ]|[ ]day[ ]of[ ])"
    rf"{_MONTH}(?:{_GAP}{_YEAR})?"
    rf"|(?<!{WORD}){_MONTH}{_GAP}{_DAY}(?!\d)(?:{_GAP}{_YEAR})?"
    rf"|(?<!{WORD}){_MONTH}{_GAP}(?:19|20)\d\d|(?:19|20)\d\d"
    r")(?!\d)"
)
# A sentence that ended is about something else. The label can also stand alone on the line above.
_AFTER: Final = re.compile(
    rf"{_LABEL}(?:(?:[^\n.;!?]|[.](?!\s)|(?<=\bst)[.]){{0,60}}?|[^\w\n]{{0,10}}\n[ \t]{{0,20}})"
    rf"(?P<date>{_DATE})",
    re.IGNORECASE,
)
_ALSO: Final = re.compile(
    rf"[ ]?(?:,|&|and|,[ ]and)[ ](?:[^\W\d]+[ ]){{0,3}}(?P<date>{_DATE})", re.IGNORECASE
)
_BEFORE: Final = re.compile(
    rf"(?P<date>{_DATE})[ ]?[(,-]?[ ]?(?:is[ ](?:his|her|their|my)[ ])?{_LABEL}", re.IGNORECASE
)
_HEADING: Final = re.compile(rf"[\s*_\"']*{_LABEL}[^\t|,;\n]{{0,30}}", re.IGNORECASE)
_CELL: Final = re.compile(rf"[\s*_\"']*(?P<date>{_DATE})[\s*_\"']*", re.IGNORECASE)
_SEPARATORS: Final = "\t|;,"


def birth_dates(text: str) -> Iterator[Match]:
    offset = 0
    while found := _AFTER.search(text, offset):
        while found:
            offset = found.end()
            yield _match(*found.span("date"))
            found = _ALSO.match(text, offset)
    for found in _BEFORE.finditer(text):
        yield _match(*found.span("date"))
    yield from _columns(text)


def _match(start: int, end: int) -> Match:
    return Match(start, end, ValueKind.BIRTHDATE, Reason.BIRTHDATE)


def _columns(text: str) -> Iterator[Match]:
    """The dates below a heading such as "DOB" in a table, down to the first line without cells."""
    separator, columns = "", list[int]()
    offset = 0
    for line in text.splitlines(keepends=True):
        if not separator or separator not in line:
            separator, columns = "", []
        if not separator or _HEADING.search(line):
            for candidate in _SEPARATORS:
                cells = line.split(candidate) if candidate in line else []
                found = [i for i, cell in enumerate(cells) if _HEADING.fullmatch(cell)]
                if found:
                    separator, columns = candidate, found
                    break
        elif columns:
            start = offset
            for index, cell in enumerate(line.split(separator)):
                if index in columns and (date := _CELL.fullmatch(cell)):
                    yield _match(start + date.start("date"), start + date.end("date"))
                start += len(cell) + 1
        offset += len(line)
