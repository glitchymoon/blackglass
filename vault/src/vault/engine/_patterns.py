import re
from collections.abc import Iterator

from contracts import PLACEHOLDER_PATTERN, ValueKind
from vault.engine._matches import WORD, Match, in_word
from vault.interfaces import Reason

_LINE_BREAKS = r"\r\n\v\f\x85\u2028\u2029"
_HORIZONTAL = rf"[^\S{_LINE_BREAKS}]"
_NEXT_LINE = rf"{_HORIZONTAL}*+(?:\r\n|[{_LINE_BREAKS}]){_HORIZONTAL}*+"
_MARKS = r"[*_~`]{0,3}+"
# Between a currency and its number, also from one table cell to the next.
_GAP = rf"{_HORIZONTAL}*+(?:\|{_HORIZONTAL}*+)?+"

_SYMBOL = (
    r"(?:(?<![^\W\d_])[a-z]{1,3}\$|[$\u00a2-\u00a5\u058f\u060b\u09f3\u0e3f\u20a0-\u20cf\ufdfc])"
)
# Everyday words such as "all", "top" and "try" are codes too, so most count only in capitals.
_CLEAR_CODE = (
    r"(?:USD|EUR|GBP|INR|CAD|AUD|JPY|CNY|CHF|HKD|NZD|Rs\.?|(?-i:"
    r"AED|AFN|AOA|ARS|AWG|AZN|BBD|BDT|BGN|BHD|BIF|BMD|BND|BRL|BTN|BWP|BYN|BZD|CLP|CNH|CRC|"
    r"CZK|DJF|DKK|DOP|DZD|EGP|ETB|FJD|FKP|GHS|GMD|GNF|"
    r"GTQ|GYD|HNL|HTG|HUF|IDR|ILS|IQD|IRR|ISK|JMD|JOD|KES|KGS|KHR|KMF|KRW|KWD|KYD|KZT|LBP|"
    r"LKR|LRD|LYD|MDL|MGA|MKD|MNT|MRU|MUR|MVR|MWK|MXN|MYR|MZN|NGN|NOK|"
    r"NPR|NTD|OMR|PAB|PGK|PKR|PLN|PYG|QAR|RMB|RSD|RUB|RWF|SBD|SCR|SEK|SGD|"
    r"SHP|SLE|SRD|SYP|SZL|THB|TJS|TND|TTD|TWD|TZS|UAH|UGX|UYU|UZS|VES|VND|"
    r"VUV|XAF|XCD|XOF|XPF|YER|ZAR|ZMW|ZWL|BTC|USDC|USDT))"
)
# These mean other things too, as in "PHP 8.2", so their number must look like money.
_UNCLEAR_CODE = (
    r"(?-i:AMD|ANG|BAM|BOB|BSD|CDF|COP|CVE|ERN|ETH|GEL|GIP|LAK|LSL|MAD|MMK|MOP|NAD|NIO|PEN|PHP|"
    r"RON|SAR|SDG|SOS|SSP|STN|TMT|TRY|WST)"
)
_CURRENCY_CODE = rf"(?:{_CLEAR_CODE}|{_UNCLEAR_CODE})"
_CURRENCY_NAME = (
    rf"(?:(?:(?:US|U\.S\.|American|Canadian|Australian|Singapore|Hong{_HORIZONTAL}Kong)"
    rf"{_HORIZONTAL}++)?+dollars?|euros?|pounds?|rupees?|yen|yuan|francs?|pesos?|won|rubles?)"
)
_SIGN = r"[+-]"
_UNSIGNED = rf"(?:\d++(?:[,.'\u2019_]\d++|{_HORIZONTAL}++\d{{3}}(?!\d))*+|[.,]\d++)"
_MAGNITUDE = (
    rf"(?:(?:{_HORIZONTAL}*+|-)(?:thousands?|millions?|billions?|trillions?|crores?|lakhs?|lacs?|"
    rf"mn|mm|mln|mio|bn|bln|tn|trn|cr|[kmbt])(?![^\W\d_]))"
)
_SOME = rf"{_UNSIGNED}{_MAGNITUDE}?+"
_GROUPED = rf"(?:\d{{1,3}}(?:(?:[,.'\u2019_]|{_HORIZONTAL})\d{{3}})++(?!\d)|\d{{5}})"
_MONEY = rf"(?:{_GROUPED}|\d{{2,}}+[.,]\d\d(?!\d)|\d++(?:[.,]\d++)?+{_MAGNITUDE})"
_CODE_BEFORE = rf"(?:{_CLEAR_CODE}|{_UNCLEAR_CODE}(?=[:|\s]*+{_SIGN}?+{_MONEY}))"
# A currency right before another number belongs to that one: "USD 5 USD 6".
_NO_NUMBER = rf"(?![.:]?+{_GAP}{_SIGN}?+{_HORIZONTAL}*+[.,]?\d)"
_ANY_CURRENCY = rf"(?:{_SYMBOL}|{_CURRENCY_CODE}{_HORIZONTAL}*+)"
_RANGE = (
    rf"(?:{_HORIZONTAL}*+-{_HORIZONTAL}*+{_ANY_CURRENCY}?+{_SOME}|"
    rf"{_HORIZONTAL}++(?:to|and){_HORIZONTAL}++{_ANY_CURRENCY}?+{_UNSIGNED}{_MAGNITUDE}|"
    rf"{_HORIZONTAL}++to{_HORIZONTAL}++{_ANY_CURRENCY}?+(?={_GROUPED}){_UNSIGNED})"
)
_PREFIX_AMOUNT = re.compile(
    rf"{_SIGN}?+(?:{_SYMBOL}|(?<!{WORD}){_CODE_BEFORE})"
    rf"(?:{_HORIZONTAL}*+:)?+{_GAP}(?P<bracket>\()?+{_SIGN}?+{_SOME}{_RANGE}?+(?(bracket)\)?+)"
    rf"(?:{_HORIZONTAL}*+(?:{_CLEAR_CODE}|{_CURRENCY_NAME})(?!{WORD}){_NO_NUMBER})?+",
    re.I,
)
_NUMBER = re.compile(rf"(?<!{WORD}){_SIGN}?+{_SOME}{_RANGE}?+", re.I)
_SUFFIX_CURRENCY = re.compile(
    rf"{_SYMBOL}|{_HORIZONTAL}++{_SYMBOL}(?!\d)|"
    rf"{_HORIZONTAL}*+(?:(?P<unclear>{_UNCLEAR_CODE})|{_CLEAR_CODE}|{_CURRENCY_NAME})(?!{WORD})|"
    rf"{_HORIZONTAL}*+\|{_HORIZONTAL}*+(?:{_SYMBOL}|{_CLEAR_CODE}(?!{WORD}))"
    rf"(?!:?{_HORIZONTAL}*+{_SIGN}?\d)",
    re.I,
)
_LOOKS_LIKE_MONEY = re.compile(rf"{_SIGN}?+{_MONEY}", re.I)
_BEFORE_NUMBER = re.compile(_NO_NUMBER, re.I)
# Across a line break, only a number that looks like money counts: "USD\n2,000,000".
_LARGE = rf"(?=\d++[,.'\u2019]\d|\d{{4}}|\d++{_MAGNITUDE})"
_LARGE_NUMBER = re.compile(rf"{_SIGN}?+{_LARGE}", re.I)
_AMOUNT_BELOW = re.compile(
    rf"(?<!\d)(?<!\d\s)(?:{_SYMBOL}|(?<!{WORD}){_CODE_BEFORE}):?+{_NEXT_LINE}"
    rf"{_SIGN}?+{_LARGE}{_SOME}",
    re.I,
)
_CURRENCY_BELOW = re.compile(
    rf"{_NEXT_LINE}"
    rf"(?:{_SYMBOL}|(?:(?P<unclear>{_UNCLEAR_CODE})|{_CLEAR_CODE}|{_CURRENCY_NAME})(?!{WORD}))"
    rf"(?!:?(?:{_NEXT_LINE}|{_HORIZONTAL}*+){_SIGN}?\d)",
    re.I,
)

_EMAIL_DOMAIN = re.compile(r"@[\w-]++(?:\.[\w-]++)++")
_EMAIL_SYMBOLS = frozenset(".!#$%&'*+/=?^_~-")
_TWO_LETTERS = re.compile(r"[^\W\d_]{2}")
_SEPARATOR = rf"(?:{_HORIZONTAL}*+[-.]{_HORIZONTAL}*+|{_HORIZONTAL}++)"
_PHONE = re.compile(
    rf"(?<!{WORD})(?<!\+)(?<!\d-)(?<!CVE-)(?:"
    rf"(?:\+\d{{1,3}}{_SEPARATOR}?)?"
    rf"(?:\(\d{{1,5}}\){_SEPARATOR}?|\d{{1,12}}{_SEPARATOR})"
    rf"(?:\(\d{{1,5}}\){_SEPARATOR}?|\d{{2,12}}{_SEPARATOR})*"
    rf"(?:\d{{2,12}}|\(\d{{1,5}}\))|"
    rf"\+?\d{{7,19}}"
    rf")(?!{WORD}|-\d)"
)
_YEARS = re.compile(rf"(?:(?:19|20)\d\d{_SEPARATOR}){{2,}}(?:19|20)\d\d")
_DATE = re.compile(r"(?:\d{4}([.\-])\d{1,2}\1\d{1,2}|\d{1,2}([.\-])\d{1,2}\2\d{4})(?=\s|\Z)")

_COUNT_LABEL = re.compile(r"tokens", re.I)
_KEY_CELL = re.compile(r"key\W*\|", re.I)
_LABEL_SEP = rf"(?:{_HORIZONTAL}|[-_])*+"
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
}
_CLOSING_QUOTES = "".join(dict.fromkeys(_QUOTES.values()))
_ASSIGNMENT = re.compile(
    rf"(?:(?P<passphrase>passphrases?)|passw(?:or)?d(?:s|\d{{1,3}}|_[a-z0-9_]{{1,30}})?+|"
    # The other labels are short, so they start a word or a part of one: DB_TOKEN, userToken.
    rf"(?:(?<!{WORD})|(?-i:(?<=[a-z0-9])(?=[A-Z])))(?:pass(?:code)?|pwd|pin|"
    rf"(?P<api>api{_LABEL_SEP}key(?:s|{_LABEL_SEP}id)?)|"
    rf"(?:access|private|secret|signing){_LABEL_SEP}key(?:s|{_LABEL_SEP}id)?|"
    rf"(?:client{_LABEL_SEP})?secrets?|(?:access{_LABEL_SEP}|refresh{_LABEL_SEP})?tokens?|key))"
    rf"(?!{WORD})[{_CLOSING_QUOTES}]?\]?{_MARKS}(?:"
    rf"(?P<strong>{_HORIZONTAL}*+(?:\([^(){_LINE_BREAKS}]*+\){_HORIZONTAL}*+)?{_MARKS}"
    rf"(?::=|={{1,3}}>?|::?|\u2192)(?:[*_~`]{{1,3}}+(?=\s))?+)|"
    rf"(?P<weak>{_HORIZONTAL}++(?:is|-|\|)(?={_HORIZONTAL}))|"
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
_OPENING_MARKS = re.compile(rf"[*_~]{{1,3}}+(?=[{''.join(_QUOTES)}])")
_FORMATTED = re.compile(r"([*_~]{1,3})(\S*[^\s*_~])\1[.,;:!?)\]}]*+")
# One closing mark alone, as in "tiger*", may belong to the password.
_PROSE_END = re.compile(r"(?:(?:\*\*|__|~~)[.,!?]*|[.,!?]+)\Z")
_PLACEHOLDER_PUNCTUATION = re.compile(r"[.,;:!?)}\]\"'*_~|`]*+(?=\s|\Z)")
_PRIVATE_KEY = re.compile(r"-----(BEGIN|END) ((?:(?!PRIVATE )[A-Z0-9]++ )*+PRIVATE KEY)-----")
_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"gh[pousr]_[A-Za-z0-9]{30,}+|github_pat_[A-Za-z0-9_]{30,}+|"
    r"(?:[sr]k_(?:live|test)_|sk-)[A-Za-z0-9_-]{16,}+|"
    r"(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])|AIza[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])|"
    r"xox[baprs]-[A-Za-z0-9-]{10,}+"
    r")"
)
# Starting only where a run of token characters starts keeps the search linear.
_JWT = re.compile(r"(?<![A-Za-z0-9_-])([A-Za-z0-9_-]++)\.(?=([A-Za-z0-9_-]++\.[A-Za-z0-9_-]++))")
_JWT_START = re.compile(r"(?<![A-Za-z0-9])eyJ")


def _assignments(text: str) -> Iterator[Match]:
    offset = 0
    # Where the last quoted text without a digit ended, by its opening quote. A later label inside
    # it reads the same text again, so without this many labels on one line take very long.
    no_digit: dict[str, int] = {}
    while label := _ASSIGNMENT.search(text, offset):
        strong = label["strong"] is not None
        passphrase = strong and label["passphrase"] is not None
        padding = (_SPACES if strong else _INLINE_SPACES).match(text, label.end())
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
                punctuation = "".join(_QUOTES) + _CLOSING_QUOTES + ".,;!?)*_~|"
                if not PLACEHOLDER_PATTERN.fullmatch(line[0].strip().strip(punctuation)):
                    yield Match(start, offset, ValueKind.SECRET, Reason.SECRET)
            continue

        marks = _OPENING_MARKS.match(text, start)
        if marks is not None:
            start = marks.end()
        quoted = _QUOTED.get(text[start])
        if quoted is None:
            placeholder = PLACEHOLDER_PATTERN.match(text, start)
            if placeholder and _PLACEHOLDER_PUNCTUATION.match(text, placeholder.end()):
                offset = placeholder.end()
                continue
        else:
            if not strong and label["weak"] is None and start < no_digit.get(text[start], 0):
                offset = start + 1
                continue
            start += 1

        value = (quoted or _UNQUOTED).match(text, start)
        if value is None or value.end() == start:
            continue
        end = value.end()
        if quoted is None:
            # A separator at the end can belong to the surrounding sentence.
            while end > start + 1 and text[end - 1] in ",;)}":
                end -= 1
            formatted = _FORMATTED.fullmatch(text, start, end)
            if formatted is not None:
                start, end = formatted.span(2)
        if strong and _COUNT_LABEL.match(label[0]) and text[start:end].isdecimal():
            continue  # max_tokens=500
        if not strong:
            # Prose can lead to another label: "api key and password: ...".
            offset = start
            candidate = text[start:end]
            if quoted is None:
                candidate = _PROSE_END.sub("", candidate.lstrip("*_~"))
            if not any(map(str.isalnum, candidate)):
                continue
            if label["weak"] is None:
                if not any(character.isdecimal() for character in candidate):
                    if quoted is not None:
                        no_digit[text[start - 1]] = end
                    continue
            elif _KEY_CELL.fullmatch(label[0]):
                # In a table, "Key" often heads something else.
                if not any(character.isdecimal() for character in candidate):
                    continue
            elif not any(
                character.isdecimal() or not (character.isalnum() or character.isspace())
                for character in candidate
            ):
                continue
        offset = value.end()
        yield Match(start, end, ValueKind.SECRET, Reason.SECRET)


def secrets(text: str) -> Iterator[Match]:
    yield from _assignments(text)
    for token in _TOKEN.finditer(text):
        yield Match(*token.span(), ValueKind.SECRET, Reason.SECRET)
    for token in _JWT.finditer(text):
        if start := _JWT_START.search(text, *token.span(1)):
            yield Match(start.start(), token.end(2), ValueKind.SECRET, Reason.SECRET)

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
    yield from _amounts(text)
    yield from _emails(text)
    yield from _phones(text)


def _amounts(text: str) -> Iterator[Match]:
    prefixed = _PREFIX_AMOUNT.finditer(text)
    current = next(prefixed, None)
    for number in _NUMBER.finditer(text):
        while current is not None and current.end() <= number.start():
            yield Match(*current.span(), ValueKind.AMOUNT, Reason.AMOUNT)
            current = next(prefixed, None)
        suffix = _SUFFIX_CURRENCY.match(text, number.end())
        if suffix is None and _LARGE_NUMBER.match(text, number.start()):
            suffix = _CURRENCY_BELOW.match(text, number.end())
        if suffix is None or (
            suffix["unclear"] and not _LOOKS_LIKE_MONEY.match(text, number.start())
        ):
            continue
        # In "USD 5 USD 6", the 5 has its currency already.
        has_currency = current is not None and current.start() < number.start()
        if not has_currency or _BEFORE_NUMBER.match(text, suffix.end()):
            yield Match(number.start(), suffix.end(), ValueKind.AMOUNT, Reason.AMOUNT)
    while current is not None:
        yield Match(*current.span(), ValueKind.AMOUNT, Reason.AMOUNT)
        current = next(prefixed, None)
    for amount in _AMOUNT_BELOW.finditer(text):
        yield Match(*amount.span(), ValueKind.AMOUNT, Reason.AMOUNT)


def _emails(text: str) -> Iterator[Match]:
    previous = 0
    for domain in _EMAIL_DOMAIN.finditer(text):
        # Formatting can touch the address on both sides, as in `_name@example.com_`.
        end = domain.end()
        while text[end - 1] in "_-":
            end -= 1
        # The sentence can go on right after the address, as in "name@example.com.2 more".
        dot = text.rfind(".", domain.start(), end)
        while dot != -1 and not _TWO_LETTERS.search(text, dot, end):
            end = dot
            dot = text.rfind(".", domain.start(), end)
        if dot == -1:
            continue
        start = domain.start()
        while start > previous and (in_word(text[start - 1]) or text[start - 1] in _EMAIL_SYMBOLS):
            start -= 1
        while start < domain.start() and not text[start].isalnum():
            start += 1
        if start < domain.start():
            yield Match(start, end, ValueKind.EMAIL, Reason.EMAIL)
        previous = domain.end()


def _phones(text: str) -> Iterator[Match]:
    offset = 0
    while phone := _PHONE.search(text, offset):
        date = _DATE.match(text, *phone.span())
        offset = phone.end() if date is None else date.end()
        if date is not None or _YEARS.fullmatch(phone[0]):
            continue
        if sum(map(str.isdecimal, phone[0])) >= 7:
            yield Match(*phone.span(), ValueKind.PHONE, Reason.PHONE)
