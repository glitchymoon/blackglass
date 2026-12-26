import re
from collections.abc import Iterator

from contracts import PLACEHOLDER_PATTERN, ValueKind
from vault.engine._matches import Match, whole_word
from vault.interfaces import Reason

_HORIZONTAL = r"[^\S\r\n\v\f\x85\u2028\u2029]"
_DASH = r"[\-\u2010\u2011\u2012\u2013\u2014\u2212]"
_CURRENCY = r"(?:US\$|CA\$|AU\$|[$€£¥₹₩₽₺₱₪₦₫]|USD|EUR|GBP|INR|CAD|AUD|JPY|CNY|CHF|HKD|NZD)"
_UNSIGNED = rf"(?:\d++(?:[,.]\d++|{_HORIZONTAL}++\d{{3}}(?!\d))*+|[.,]\d++)"
_SIGN = r"[+\-\u2212]"
_MAGNITUDE = rf"(?:{_HORIZONTAL}*+(?:thousand|million|billion|crore|lakh|bn|[kmb])(?![^\W\d]))?+"
_NUMBER = re.compile(rf"(?<!\w){_SIGN}?{_UNSIGNED}{_MAGNITUDE}", re.I)
_PREFIX_AMOUNT = re.compile(
    rf"(?<!\w){_SIGN}?{_CURRENCY}{_HORIZONTAL}*+{_SIGN}?{_UNSIGNED}{_MAGNITUDE}", re.I
)
_SUFFIX_CURRENCY = re.compile(rf"{_HORIZONTAL}*+{_CURRENCY}(?!\w)", re.I)

_EMAIL = re.compile(
    r"(?<![\w.!#$%&*+/=?^`{|}~@-])"
    r"\w[\w.!#$%&'*+/=?^`{|}~+-]{0,63}+@"
    r"(?:[\w-]{1,63}\.)+[^\W\d_]{2,63}(?![\w@-]|\.[\w-])"
)
_SEPARATOR = rf"(?:{_HORIZONTAL}*+(?:{_DASH}|\.){_HORIZONTAL}*+|{_HORIZONTAL}++)"
_PHONE = re.compile(
    rf"(?<![\w+])(?<!\d{_DASH})(?:"
    rf"\+?\d{{7,15}}|"
    rf"(?:\+\d{{1,3}}{_SEPARATOR})?"
    rf"(?:\(\d{{2,5}}\){_SEPARATOR}?|\d{{1,4}}{_SEPARATOR})"
    rf"(?:\d{{2,4}}{_SEPARATOR}){{0,2}}\d{{2,4}}"
    rf")(?![\w]|{_DASH}\d)"
)
_DATE = re.compile(r"(?:\d{4}([.\-])\d{1,2}\1\d{1,2}|\d{1,2}([.\-])\d{1,2}\2\d{4})")

_LABEL_SEP = rf"(?:{_HORIZONTAL}|{_DASH}|_)*+"
_ASSIGNMENT = re.compile(
    rf"(?<!\w)(?:pass(?:word|wd|phrase)?|pwd|"
    rf"(?:api|access|private|secret|signing){_LABEL_SEP}key(?:{_LABEL_SEP}id)?|"
    rf"(?:client{_LABEL_SEP})?secret|(?:access{_LABEL_SEP}|refresh{_LABEL_SEP})?token|key)"
    rf"[\"'\u2019\u201d`]?\s*+[:=]\s*+",
    re.I,
)
_QUOTES = {
    '"': '"',
    "'": "'",
    "`": "`",
    "\u2018": "\u2019",
    "\u201c": "\u201d",
    "\u00ab": "\u00bb",
    "\u2039": "\u203a",
}
_QUOTED = {
    opening: re.compile(rf"(?:\\[^\r\n]|[^{re.escape(closing)}\\\r\n])*+")
    for opening, closing in _QUOTES.items()
}
_UNQUOTED = re.compile(r"\S++")
_PLACEHOLDER_PUNCTUATION = re.compile(r"[.!?]*+(?=[\s,;)}]|\Z)")
_PRIVATE_KEY = re.compile(r"-----(BEGIN|END) ((?:(?!PRIVATE )[A-Z0-9]++ )*+PRIVATE KEY)-----")
_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_])(?:"
    r"gh[pousr]_[A-Za-z0-9]{30,}+|github_pat_[A-Za-z0-9_]{30,}+|"
    r"(?:[sr]k_(?:live|test)_|sk-)[A-Za-z0-9_-]{16,}+|"
    r"(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])|AIza[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])|"
    r"xox[baprs]-[A-Za-z0-9-]{10,}+|"
    r"eyJ[A-Za-z0-9_-]++\.[A-Za-z0-9_-]++\.[A-Za-z0-9_-]++"
    r")"
)


def _assignments(text: str) -> Iterator[Match]:
    offset = 0
    while label := _ASSIGNMENT.search(text, offset):
        start = offset = label.end()
        if start == len(text):
            return
        quoted = _QUOTED.get(text[start])
        if quoted is None:
            placeholder = PLACEHOLDER_PATTERN.match(text, start)
            if placeholder and _PLACEHOLDER_PUNCTUATION.match(text, placeholder.end()):
                offset = placeholder.end()
                continue
        else:
            start += 1

        value = (quoted or _UNQUOTED).match(text, start)
        if value is None or value.end() == start:
            continue
        end = offset = value.end()
        if quoted is None:
            # A separator at the end can belong to the surrounding sentence.
            while end > start + 1 and text[end - 1] in ",;)}":
                end -= 1
        yield Match(start, end, ValueKind.SECRET, Reason.SECRET)


def secrets(text: str) -> Iterator[Match]:
    yield from _assignments(text)
    for token in _TOKEN.finditer(text):
        yield Match(*token.span(), ValueKind.SECRET, Reason.SECRET)

    start = 0
    key_type = None
    for delimiter in _PRIVATE_KEY.finditer(text):
        if key_type is None and delimiter[1] == "BEGIN":
            start, key_type = delimiter.start(), delimiter[2]
        elif key_type == delimiter[2] and delimiter[1] == "END":
            yield Match(start, delimiter.end(), ValueKind.SECRET, Reason.SECRET)
            key_type = None
    # A truncated key still contains private material.
    if key_type is not None:
        yield Match(start, len(text), ValueKind.SECRET, Reason.SECRET)


def personal_data(text: str) -> Iterator[Match]:
    for amount in _PREFIX_AMOUNT.finditer(text):
        if whole_word(text, *amount.span()):
            yield Match(*amount.span(), ValueKind.AMOUNT, Reason.AMOUNT)
    for number in _NUMBER.finditer(text):
        suffix = _SUFFIX_CURRENCY.match(text, number.end())
        if suffix and whole_word(text, number.start(), suffix.end()):
            yield Match(number.start(), suffix.end(), ValueKind.AMOUNT, Reason.AMOUNT)
    for email in _EMAIL.finditer(text):
        if whole_word(text, *email.span()):
            yield Match(*email.span(), ValueKind.EMAIL, Reason.EMAIL)
    for phone in _PHONE.finditer(text):
        value = phone[0]
        if (
            7 <= sum(character.isdecimal() for character in value) <= 15
            and not _DATE.fullmatch(value)
            and whole_word(text, *phone.span())
        ):
            yield Match(*phone.span(), ValueKind.PHONE, Reason.PHONE)
