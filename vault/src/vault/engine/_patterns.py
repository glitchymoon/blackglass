import re
from collections.abc import Iterator

from contracts import PLACEHOLDER_PATTERN, ValueKind
from vault.engine._matches import Match, whole_word
from vault.interfaces import Reason

_HORIZONTAL = r"[^\S\r\n\v\f\x85\u2028\u2029]"
_SYMBOL = r"(?:US\$|CA\$|AU\$|[$€£¥₹₩₽₺₱₪₦₫])"
_CURRENCY_CODE = r"(?:USD|EUR|GBP|INR|CAD|AUD|JPY|CNY|CHF|HKD|NZD|Rs\.?)"
_CURRENCY_NAME = r"(?:dollars?|euros?|pounds?|rupees?|yen|yuan|francs?|pesos?|won|rubles?)"
_UNSIGNED = rf"(?:\d++(?:[,.]\d++|{_HORIZONTAL}++\d{{3}}(?!\d))*+|[.,]\d++)"
_SIGN = r"[+-]"
_MAGNITUDE = rf"(?:{_HORIZONTAL}*+(?:thousand|million|billion|crore|lakh|bn|[kmb])(?![^\W\d]))?+"
_NUMBER = re.compile(rf"(?<!\w){_SIGN}?{_UNSIGNED}{_MAGNITUDE}", re.I)
_PREFIX_AMOUNT = re.compile(
    rf"(?:(?<![^\W\d]){_SIGN}?{_SYMBOL}|(?<!\w){_SIGN}?{_CURRENCY_CODE})"
    rf"{_HORIZONTAL}*+{_SIGN}?{_UNSIGNED}{_MAGNITUDE}(?!\w)",
    re.I,
)
_SUFFIX_CURRENCY = re.compile(
    rf"{_HORIZONTAL}*+(?:{_SYMBOL}|(?:{_CURRENCY_CODE}|{_CURRENCY_NAME})(?!\w))", re.I
)

_EMAIL = re.compile(
    r"(?<![\w.!#$%&*+/=?^`{|}~@-])"
    r"\w[\w.!#$%&'*+/=?^`{|}~+-]{0,63}+@"
    r"(?:[\w-]{1,63}\.)+[^\W\d_]{2,63}(?![\w@-]|\.[\w-])"
)
_SEPARATOR = rf"(?:{_HORIZONTAL}*+[-.]{_HORIZONTAL}*+|{_HORIZONTAL}++)"
_PHONE = re.compile(
    rf"(?<![\w+])(?<!\d-)(?:"
    rf"\+?\d{{7,15}}|"
    rf"(?:\+\d{{1,3}}{_SEPARATOR})?"
    rf"(?:\(\d{{2,5}}\){_SEPARATOR}?|\d{{1,4}}{_SEPARATOR})"
    rf"(?:\d{{2,4}}{_SEPARATOR}){{0,2}}\d{{2,4}}"
    rf")(?!\w|-\d)"
)
_DATE = re.compile(r"(?:\d{4}([.\-])\d{1,2}\1\d{1,2}|\d{1,2}([.\-])\d{1,2}\2\d{4})")

_LABEL_SEP = rf"(?:{_HORIZONTAL}|[-_])*+"
_LINE_BREAKS = r"\r\n\v\f\x85\u2028\u2029"
_QUOTES = {
    '"': '"',
    "'": "'",
    "`": "`",
    "\u2018": "\u2019",
    "\u201a": "\u2019",
    "\u201c": "\u201d",
    "\u201e": "\u201d",
    "\u00ab": "\u00bb",
    "\u2039": "\u203a",
    "\uff07": "\uff07",
    "\uff02": "\uff02",
}
_CLOSING_QUOTES = "".join(dict.fromkeys(_QUOTES.values()))
_ASSIGNMENT = re.compile(
    rf"(?<!\w)(?:(?P<passphrase>passphrase)|pass(?:word|wd|code)?|pwd|pin|"
    rf"(?P<api>api{_LABEL_SEP}key(?:{_LABEL_SEP}id)?)|"
    rf"(?:access|private|secret|signing){_LABEL_SEP}key(?:{_LABEL_SEP}id)?|"
    rf"(?:client{_LABEL_SEP})?secret|(?:access{_LABEL_SEP}|refresh{_LABEL_SEP})?token|key)"
    rf"(?!\w)[{_CLOSING_QUOTES}]?(?:"
    rf"(?P<strong>{_HORIZONTAL}*+(?:\([^(){_LINE_BREAKS}]*+\){_HORIZONTAL}*+)?[:=])|"
    rf"(?P<weak>{_HORIZONTAL}++(?:is|-)(?={_HORIZONTAL}))|"
    rf"(?(api){_HORIZONTAL}++|(?!)))",
    re.I,
)
_QUOTED = {
    opening: re.compile(rf"(?:\\[^{_LINE_BREAKS}]|[^{closing}\\{_LINE_BREAKS}])*+")
    for opening, closing in _QUOTES.items()
}
_SPACES = re.compile(r"\s++")
_INLINE_SPACES = re.compile(rf"{_HORIZONTAL}++")
_LINE = re.compile(rf"[^{_LINE_BREAKS}]++")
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
        strong = label["strong"] is not None
        passphrase = strong and label["passphrase"] is not None
        spaces = _SPACES if strong and not passphrase else _INLINE_SPACES
        padding = spaces.match(text, label.end())
        start = offset = padding.end() if padding is not None else label.end()
        if start == len(text):
            return

        if not strong:
            next_label = _ASSIGNMENT.match(text, start)
            if next_label is not None and next_label["strong"] is not None:
                continue

        if passphrase:
            line = _LINE.match(text, start)
            if line is not None:
                offset = line.end()
                punctuation = "".join(_QUOTES) + _CLOSING_QUOTES + ".,;!?)"
                if not PLACEHOLDER_PATTERN.fullmatch(line[0].strip().strip(punctuation)):
                    yield Match(start, offset, ValueKind.SECRET, Reason.SECRET)
            continue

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
        if not strong:
            candidate = text[start:end] if quoted is not None else text[start:end].rstrip(".,!?")
            if label["weak"] is None:
                if not any(character.isdecimal() for character in candidate):
                    continue
            elif not any(
                character.isdecimal() or not (character.isalnum() or character.isspace())
                for character in candidate
            ):
                continue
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
        start = amount.start()
        if whole_word(text, *amount.span()) or (start > 0 and text[start - 1].isdecimal()):
            yield Match(*amount.span(), ValueKind.AMOUNT, Reason.AMOUNT)
    for number in _NUMBER.finditer(text):
        suffix = _SUFFIX_CURRENCY.match(text, number.end())
        if suffix and (
            whole_word(text, number.start(), suffix.end())
            or (suffix.end() < len(text) and text[suffix.end()].isdecimal())
        ):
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
