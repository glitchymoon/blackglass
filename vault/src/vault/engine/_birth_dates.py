"""Dates of birth. Other dates stay readable, because an AI tool needs most of them.

The masked text is read again to look for leaks. So nothing here may look past one of our own
placeholders, or the next ordinary date would take the place of the one that was hidden.
"""

import re
from collections.abc import Iterator
from typing import Final

from contracts import ValueKind
from vault.engine._matches import WORD, Match
from vault.interfaces import Reason

type _Span = tuple[int, int]

_JOIN: Final = r"[\s_-]{0,3}"
_LABEL: Final = re.compile(
    rf"(?<!{WORD})(?:"
    r"(?P<born>born)(?!\s+by\b)"  # "costs born by the client"
    r"|(?<=\()(?P<short>b\.?)(?=[ ]?\d)"
    r"|d(?:[./-][ ]?)?o(?:[./-][ ]?)?b(?P<dobs>s)?\b\.?"
    rf"|(?:date(?P<dates>s)?|year|month|day)(?:{_JOIN}and{_JOIN}place)?{_JOIN}of{_JOIN}births?"
    rf"|birth{_JOIN}(?:date|day)(?P<birthdays>s)?"
    # Our own placeholder is no label.
    rf")(?!{WORD}|_\d)",
    re.IGNORECASE,
)

_MONTH: Final = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?![^\W\d_])"
    r"(?:\.(?=[ ,]{0,2}['\u2019]?\d))?"  # not the end of a sentence
)
_DAY: Final = r"\d{1,2}(?:st|nd|rd|th)?"
_GAP: Final = r"[\s,./\u2010-\u2015-]{1,3}"
_SLASH: Final = r"[ ]?[/.\u2010-\u2015-][ ]?"
_YEAR: Final = r"(?:(?:19|20)\d\d|['\u2019]?\d\d)"
_DATE: Final = (
    r"(?<![\d.])(?:"
    rf"\d{{4}}{_SLASH}\d{{1,2}}{_SLASH}\d{{1,2}}"
    rf"|\d{{1,2}}{_SLASH}\d{{1,2}}{_SLASH}(?:\d{{4}}|\d\d)"
    rf"|\d{{1,2}}[ ]\d{{1,2}}[ ]\d{{4}}|\d{{1,2}}{_SLASH}\d{{4}}"
    rf"|{_DAY}(?:{_GAP}|[ ]of[ ]|[ ]day[ ]of[ ])?{_MONTH}(?:(?:{_GAP})?{_YEAR})?"
    rf"|(?<!{WORD}){_MONTH}{_GAP}{_DAY}(?!\d)(?:{_GAP}{_YEAR})?"
    rf"|(?<!{WORD}){_MONTH}{_GAP}(?:19|20)\d\d|(?:19|20)\d\d"
    r")(?!\d)"
)
_ANY_DATE: Final = re.compile(_DATE, re.IGNORECASE)

_NOT_OURS: Final = r"(?!\[[A-Z]+_\d)"
# "DOB (dd/mm/yyyy): ", a form with the date a line or two below, "date of birth for Mrs A is".
_AFTER_LABEL: Final = re.compile(
    rf"(?:[ ]?\([^()\n]{{0,30}}\))?(?:{_NOT_OURS}[^\w\n]){{0,12}}"
    rf"(?:\r?\n(?:{_NOT_OURS}[^\w\n]){{0,20}}){{0,3}}"
    rf"(?:(?!(?:before|after|by|since|until)\b)[^\W\d_]+[.']?[ ]){{0,6}}?(?P<date>{_DATE})",
    re.IGNORECASE,
)
# "born in St. Ives on 3 May 1980". A sentence that ended is about something else.
_AFTER_BORN: Final = re.compile(
    rf"(?:(?:{_NOT_OURS}(?:[^\n.;!?]|[.](?!\s)|(?<=\bst)[.])){{0,60}}?"
    rf"|(?:[ ][^\W\d_]+){{0,4}}[ ]?\r?\n[ ]{{0,8}}(?:[^\W\d_]+[ ]){{0,4}})(?P<date>{_DATE})",
    re.IGNORECASE,
)
# After "dates of birth", or for twins.
_ALSO: Final = re.compile(
    rf"(?:[ ]?(?:,[ ]and|,|&|and|\r?\n)[^\w\n\[]{{0,5}})(?P<date>{_DATE})", re.IGNORECASE
)
_BEFORE: Final = re.compile(
    rf"(?P<date>{_DATE})[ ]?(?:\(|is[ ](?:(?:his|her|their|my|the)[ ])?)(?={_LABEL.pattern})",
    re.IGNORECASE,
)

_SEPARATORS: Final = ("\t", "|", ";", ",", "  ")
_MAX_HEADING: Final = 40
_SPACES: Final = re.compile(r"[ ]{2,}")


def birth_dates(text: str) -> Iterator[Match]:
    for start, end in _spans(text):
        yield Match(start, end, ValueKind.BIRTHDATE, Reason.BIRTHDATE)


def _spans(text: str) -> Iterator[_Span]:
    for label in _LABEL.finditer(text):
        after = _AFTER_BORN if label["born"] else _AFTER_LABEL
        found = after.match(text, label.end())
        several = label["born"] or label["dobs"] or label["dates"] or label["birthdays"]
        while found:
            yield found.span("date")
            found = _ALSO.match(text, found.end()) if several else None
    for found in _BEFORE.finditer(text):
        yield found.span("date")
    yield from _table_spans(text)


def _table_spans(text: str) -> Iterator[_Span]:
    """The dates in a column headed "DOB", or in a row that starts with it."""
    separator, columns, width = "", frozenset[int](), 0
    offset = 0
    for whole_line in text.splitlines(keepends=True):
        line = whole_line.rstrip("\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029")
        if _LABEL.search(line):
            separator, columns, width = _headings(line)
            for start, end in _row_spans(line):
                yield offset + start, offset + end
        elif separator:
            cells = _cells(line, separator)
            # A line of prose has commas too, but not as many as the headings.
            exact = separator not in "\t|"
            if len(cells) < 2 or (exact and len(cells) != width):
                separator = ""
            else:
                for index, (start, end) in enumerate(cells):
                    if index in columns and (date := _ANY_DATE.search(line, start, end)):
                        yield offset + date.start(), offset + date.end()
        offset += len(whole_line)


def _headings(line: str) -> tuple[str, frozenset[int], int]:
    if not _ANY_DATE.search(line):
        for separator in _SEPARATORS:
            cells = _cells(line, separator) if separator in line else []
            columns = frozenset(
                index
                for index, (start, end) in enumerate(cells)
                if _is_heading(line[start:end], strict=separator not in "\t|")
            )
            if columns:
                return separator, columns, len(cells)
    return "", frozenset(), 0


def _is_heading(cell: str, *, strict: bool) -> bool:
    """Whether a cell only names a date of birth. With commas, "born in Leeds" may be prose."""
    cell = cell.strip()
    if len(cell) > _MAX_HEADING or not (label := _LABEL.search(cell)):
        return False
    return not strict or not label["born"] or label[0] == cell.strip("\"'")


def _row_spans(line: str) -> Iterator[_Span]:
    for separator in _SEPARATORS:
        cells = _cells(line, separator) if separator in line else []
        cells = [(start, end) for start, end in cells if line[start:end].strip()]
        if len(cells) < 3 or not _is_heading(line[slice(*cells[0])], strict=True):
            continue
        dates = [_ANY_DATE.search(line, start, end) for start, end in cells[1:]]
        if all(dates):
            yield from (date.span() for date in dates if date)
            return


def _cells(line: str, separator: str) -> list[_Span]:
    """Where each cell is. A separator between quotes is text, unless a quote never closes."""
    if separator == "  ":
        breaks = [match.span() for match in _SPACES.finditer(line)]
    else:
        breaks: list[_Span] = []
        everything: list[_Span] = []
        quoted = False
        for match in re.finditer(rf'"|{re.escape(separator)}', line):
            if match[0] == '"':
                quoted = not quoted
            else:
                everything.append(match.span())
                if not quoted:
                    breaks.append(match.span())
        if quoted:
            breaks = everything
    starts = [0, *(end for _, end in breaks)]
    ends = [*(start for start, _ in breaks), len(line)]
    return list(zip(starts, ends, strict=True))
