"""Dates of birth. Other dates stay readable, because an AI tool needs most of them.

Only for the original text, once. In masked text a placeholder stands where the date was, and the
next ordinary date would take its place.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final

from contracts import ValueKind
from vault.engine._matches import WORD, Match
from vault.interfaces import Reason

type _Span = tuple[int, int]

_JOIN: Final = r"[\s_-]{0,3}"
_LABEL: Final = re.compile(
    # Also inside "patientDob".
    rf"(?:(?<!{WORD})|(?-i:(?<=[a-z])(?=[A-Z])))(?:"
    r"(?P<born>born)(?!\s+(?:by|before|after|since|until|between)\b)"  # "costs born by the client"
    r"|(?<=\()(?P<short>b\.?)(?=[ ]?\d)"
    r"|d[ ./-]{0,2}o[ ./-]{0,2}b(?P<dobs>s)?\b\.?"
    rf"|(?P<place>place(?:{_JOIN}and{_JOIN}|/))?(?:date(?P<dates>s)?|year|month|day)"
    rf"(?:(?:{_JOIN}and{_JOIN}|/)place)?{_JOIN}of{_JOIN}births?"
    rf"|birth{_JOIN}(?:date|day)(?P<birthdays>s)?"
    rf")(?!{WORD})",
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
    rf"\d{{4}}{_SLASH}(?:\d{{1,2}}|{_MONTH}){_SLASH}\d{{1,2}}"
    rf"|\d{{1,2}}{_SLASH}\d{{1,2}}{_SLASH}(?:\d{{4}}|\d\d)"
    rf"|\d{{1,2}}[ ]\d{{1,2}}[ ]\d{{4}}|\d{{1,2}}{_SLASH}\d{{4}}"
    rf"|{_DAY}(?:{_GAP}|[ ]of[ ]|[ ]day[ ]of[ ])?{_MONTH}(?:(?:{_GAP})?{_YEAR})?"
    rf"|(?<!{WORD}){_MONTH}{_GAP}{_DAY}(?!\d)(?:{_GAP}{_YEAR})?"
    rf"|(?<!{WORD}){_MONTH}{_GAP}(?:19|20)\d\d|(?:19|20)\d\d"
    r")(?!\d)"
)
_ANY_DATE: Final = re.compile(_DATE, re.IGNORECASE)

# Spaces, or the dots and lines of a form.
_BLANK: Final = r"(?:[^\w\n]|_)"
_FORMAT_HINT: Final = r"(?:\([^()\n]{0,30}\)|[\[(]?(?:[dmy]{1,4}[ ./-]?){2,3}(?![^\W\d_])[\])]?)"
_WEEKDAY: Final = r"(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]{0,6}\.?,?[ ])?"
# "DOB (dd/mm/yyyy): ", a form with the date a line or two below, "date of birth for Mrs A is".
_AFTER_LABEL: Final = re.compile(
    rf"[ ]{{0,3}}{_FORMAT_HINT}?{_BLANK}{{0,80}}(?:\r?\n{_BLANK}{{0,80}}){{0,3}}"
    rf"(?:(?!(?:before|after|by|since|until)\b)[^\W\d_]+(?:[.':][ ]?|[ ])){{0,6}}?"
    rf"{_WEEKDAY}(?P<date>{_DATE})",
    re.IGNORECASE,
)
# As in "born in St. Ives on 3 May 1980". A sentence that ended is about something else.
_AFTER_BORN: Final = re.compile(
    rf"(?:(?:[^\n.;!?]|[.](?!\s)|(?<=\bst)[.]|(?<=\b[a-z])[.]){{0,60}}?"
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

_WIDE: Final = "  "
_SEPARATORS: Final = ("\t", "|", ";", ",", _WIDE)
_FILLED_IN: Final = re.compile(r"[ ]?[:=][ ]?\w")
_MAX_HEADING: Final = 40
_MAX_COLUMNS: Final = 20
_SPACES: Final = re.compile(r"[ ]{2,}")


def birth_dates(text: str) -> Iterator[Match]:
    for start, end in _spans(text):
        yield Match(start, end, ValueKind.BIRTHDATE, Reason.BIRTHDATE)


def _spans(text: str) -> Iterator[_Span]:
    for label in _LABEL.finditer(text):
        # A place can stand before the date: "Leeds, 12 September 1958".
        after = _AFTER_BORN if label["born"] or label["place"] else _AFTER_LABEL
        found = after.match(text, label.end())
        several = label["born"] or label["dobs"] or label["dates"] or label["birthdays"]
        while found:
            yield found.span("date")
            found = _ALSO.match(text, found.end()) if several else None
    for found in _BEFORE.finditer(text):
        yield found.span("date")
    yield from _table_spans(text)


@dataclass
class _Table:
    separator: str
    headings: list[_Span]
    columns: set[int]

    def find(self, line: str) -> Iterator[_Span]:
        """The birth dates of one row, also if it has a cell too many or too few."""
        cells = _cells(line, self.separator)
        if len(cells) < 2:
            return
        extra = len(cells) - len(self.headings)
        if len(self.columns) > _MAX_COLUMNS:
            # No real table, and one column at a time would take very long.
            yield from (date.span() for date in _ANY_DATE.finditer(line))
            return
        for column in self.columns:
            if extra and self.separator == _WIDE:
                yield from self._below(line, column)
                continue
            # A comma inside an address, say, moves the cells after it.
            for index in {column, column + extra}:
                if 0 <= index < len(cells) and (date := _ANY_DATE.search(line, *cells[index])):
                    yield date.span()

    def _below(self, line: str, column: int) -> Iterator[_Span]:
        start, end = self.headings[column]
        if column + 1 < len(self.headings):
            end = self.headings[column + 1][0] - 1
        for date in _ANY_DATE.finditer(line):
            if date.start() < end and date.end() > start:
                yield date.span()


def _table_spans(text: str) -> Iterator[_Span]:
    """The dates in a column headed "DOB", or in a row that starts with it."""
    table: _Table | None = None
    offset = 0
    for whole_line in text.splitlines(keepends=True):
        line = whole_line.rstrip("\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029")
        has_label = _LABEL.search(line) is not None
        if not line.strip():
            table = None
        elif has_label and (new := _headings(line)):
            if table and (table.separator, len(table.headings)) == (
                new.separator,
                len(new.headings),
            ):
                new.columns |= table.columns  # it may be a row with a remark such as "DOB unknown"
            table = new
        else:
            spans = set(table.find(line) if table else ())
            if has_label:
                spans.update(_row_spans(line))
            for start, end in spans:
                yield offset + start, offset + end
        offset += len(whole_line)


def _headings(line: str) -> _Table | None:
    if _ANY_DATE.search(line):
        return None
    for separator in _SEPARATORS:
        cells = _cells(line, separator) if separator in line else []
        if sum(1 for start, end in cells if line[start:end].strip()) < 2:
            continue
        columns = {
            index
            for index, (start, end) in enumerate(cells)
            if _is_heading(line[start:end], strict=separator not in "\t|")
        }
        if columns:
            return _Table(separator, cells, columns)
    return None


def _is_heading(cell: str, *, strict: bool) -> bool:
    """Whether a cell only names a date of birth. With commas, "born in Leeds" may be prose."""
    cell = cell.strip()
    if len(cell) > _MAX_HEADING or not (label := _LABEL.search(cell)):
        return False
    if _FILLED_IN.match(cell, label.end()):
        return False  # "DOB: not known"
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
    if separator == _WIDE:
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
