import re
from collections.abc import Iterator

from contracts import PLACEHOLDER_PATTERN, ValueKind
from vault.engine._birth_dates import birth_dates
from vault.engine._matches import UNSPACED, WORD, Match, in_word
from vault.interfaces import Reason

_LINE_BREAKS = r"\r\n\v\f\x85\u2028\u2029"
_HORIZONTAL = rf"[^\S{_LINE_BREAKS}]"
_NEXT_LINE = rf"{_HORIZONTAL}*+(?:\r\n|[{_LINE_BREAKS}]){_HORIZONTAL}*+"
_MARKS = r"[*_~`]{0,3}+"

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
    r"(?-i:AMD|ANG|BAM|BOB|BSD|CDF|COP|ERN|ETH|GEL|GIP|LAK|LSL|MAD|MMK|MOP|NAD|NIO|PEN|PHP|"
    r"RON|SAR|SDG|SOS|SSP|STN|TMT|TRY|WST)"
)
_CURRENCY_NAME = (
    rf"(?:(?:(?:US|U\.S\.|American|Canadian|Australian|Singapore|Hong{_HORIZONTAL}Kong)"
    rf"{_HORIZONTAL}++)?+dollars?|euros?|pounds?|rupees?|yen|yuan|francs?|pesos?|won|rubles?)"
)
_SIGN = r"[+-]"
_UNSIGNED = rf"(?:(?:(?<!Rs)[.,])?\d++(?:[,.'\u2019_]\d++|{_HORIZONTAL}++\d{{3}}(?!\d))*+)"
_MAGNITUDE = (
    rf"(?:(?:{_HORIZONTAL}*+|-)(?:thousands?|millions?|billions?|trillions?|crores?|lakhs?|lacs?|"
    rf"mn|mm|mln|mio|bn|bln|tn|trn|cr|[kmbt])(?![^\W\d_]))"
)
_SOME = rf"{_UNSIGNED}{_MAGNITUDE}?+"
_GROUPED = rf"(?:\d{{1,3}}(?:(?:[,.'\u2019_]|{_HORIZONTAL})\d{{3}})++(?!\d)|\d{{5}})"
_MONEY = rf"(?:{_GROUPED}|\d{{2,}}+[.,]\d\d(?!\d)|\d++(?:[.,]\d++)?+{_MAGNITUDE})"
_RANGE_CURRENCY = rf"(?P<inside>{_SYMBOL}|{_CLEAR_CODE}{_HORIZONTAL}*+)?+"
_RANGE = (
    # Not "$5 -$6", where the dash is a minus.
    rf"(?:(?:(?!{_HORIZONTAL}++-(?:{_SYMBOL}|{_CLEAR_CODE})){_HORIZONTAL}*+-{_HORIZONTAL}*+|{_HORIZONTAL}++(?:to|and){_HORIZONTAL}++"
    rf"(?=(?:{_SYMBOL}|{_CLEAR_CODE}{_HORIZONTAL}*+)?+(?:{_GROUPED}|{_UNSIGNED}{_MAGNITUDE})))"
    rf"{_RANGE_CURRENCY}{_SOME})"
)
_NUMBER = re.compile(rf"{_SIGN}?+{_SOME}{_RANGE}?+", re.I)
# The number at the end of a word such as "Q1" goes no further: "Q1 - 5,000 USD", "Q1 500 USD".
_NUMBER_IN_WORD = re.compile(rf"\d++(?:[,.'\u2019_]\d++)*+{_MAGNITUDE}?+(?P<inside>(?!))?+", re.I)
_LETTER = rf"[^\W\d_{UNSPACED}]"
_CURRENCY = re.compile(
    rf"(?P<symbol>{_SYMBOL})|(?<!{_LETTER})"
    rf"(?:(?P<unclear>{_UNCLEAR_CODE})|{_CLEAR_CODE}|(?P<name>{_CURRENCY_NAME}))(?!{_LETTER})",
    re.I,
)
_LOOKS_LIKE_MONEY = re.compile(rf"{_SIGN}?+{_MONEY}", re.I)
_LARGE = re.compile(rf"{_SIGN}?+(?:{_GROUPED}|\d{{4}}|\d++[,.]\d\d(?!\d)|{_MONEY})", re.I)
_YEAR = re.compile(r"(?:19|20)\d\d")
_LARGE_IN_WORD = re.compile(rf"\d++[,.'\u2019]\d|\d{{4}}|\d++{_MAGNITUDE}", re.I)
# What can stand between a currency and its number, also from one table cell or line to the next.
_GAP_BEFORE = re.compile(
    rf"(?P<closed>\))?+{_HORIZONTAL}*+(?P<colon>:{_HORIZONTAL}*+)?+"
    rf"(?:(?P<cell>\|{_HORIZONTAL}*+)|(?P<line>{_NEXT_LINE}))?+_{{0,3}}+(?P<bracket>{_SIGN}?+\({_HORIZONTAL}*+)?+"
)
_GAP_AFTER = re.compile(
    rf"(?P<bracket>\))?+{_HORIZONTAL}*+(?:(?P<cell>\|{_HORIZONTAL}*+)|(?P<line>{_NEXT_LINE}))?+(?P<open>\()?+"
)
_SPACE_AFTER = re.compile(rf"{_HORIZONTAL}*+")
_BEFORE_NUMBER = re.compile(rf"[\s.:|]*+\(?+\s*+{_SIGN}?+\s*+[.,]?\d")
_BESIDE_NUMBER = re.compile(rf":?{_HORIZONTAL}*+\(?+{_SIGN}?+\d")

_EMAIL_DOMAIN = re.compile(r"@[\w-]++(?:\.[\w-]++)++")
_EMAIL_SYMBOLS = frozenset(".!#$%&'*+/=?^_~-")
_TWO_LETTERS = re.compile(r"[^\W\d_]{2}")
_SEPARATOR = rf"(?:{_HORIZONTAL}*+[-.]{_HORIZONTAL}*+|{_HORIZONTAL}++)"
_PHONE = re.compile(
    rf"(?<!{WORD})(?<!\+)(?<!\d-)(?<!CVE-)(?<![^\W_]_)(?:"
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
# With these labels, "password->hunter2" is no code. "token->next2" and "key->size1" often are.
_PASSWORD_LABEL = re.compile(r"pass|pwd|pin", re.I)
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
    rf"(?:(?<={_HORIZONTAL})is{_HORIZONTAL}*+)?+(?::=|={{1,3}}>?|::?|\u2192)(?:[*_~`]{{1,3}}+(?=\s))?+)|"
    # Not "def token(self) -> str:", so the brackets need a space before them.
    rf"(?P<arrow>(?:{_HORIZONTAL}++\([^(){_LINE_BREAKS}]*+\))?+{_HORIZONTAL}*+-{{1,2}}>)|"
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
# Table, quote, list and code block marks between a label and its value.
_MARK = rf"[|>*+\u2022\u2023\u25e6-]{_HORIZONTAL}++"
_BLOCK = rf"(?:(?:`{{3,}}+|~{{3,}}+)[\w+-]*+|\"{{3}}|'{{3}}){_HORIZONTAL}*+[{_LINE_BREAKS}]\s*+"
_STRUCTURE = re.compile(rf"(?:{_MARK}|{_BLOCK})*+")
_STRUCTURE_BELOW = re.compile(rf"(?:{_MARK}|\d{{1,2}}[.)]{_HORIZONTAL}++|{_BLOCK})*+")
_LINE_BREAK = re.compile(rf"[{_LINE_BREAKS}]")
# An empty table cell, or in YAML a value on the next lines.
_BAR_BELOW = re.compile(rf"[|>][+-]?+\d?+[+-]?+{_HORIZONTAL}*+(?:[{_LINE_BREAKS}]\s*+|\Z)")
_LONG_QUOTE = re.compile(r"``++|\"{3,}+|'{3,}+")
_NOT_A_SECRET = frozenset({"true", "false", "none", "null", "inherit"})
_OPENING_MARKS = re.compile(rf"[*_~]{{1,3}}+(?=[{''.join(_QUOTES)}])")
_FORMATTED = re.compile(r"([*_~]{1,3})(\S*[^\s*_~])\1[.,;:!?)\]}]*+")
# One closing mark alone, as in "tiger*", may belong to the password.
_PROSE_END = re.compile(r"(?:(?:\*\*|__|~~)[.,!?]*|(?<![.,!?])[.,!?]+)\Z")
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
    line_start = 0
    while label := _ASSIGNMENT.search(text, offset):
        strong = label["strong"] is not None
        arrow = label["arrow"] is not None
        passphrase = (strong or arrow) and label["passphrase"] is not None
        padding = (_SPACES if strong or arrow else _INLINE_SPACES).match(text, label.end())
        start = offset = padding.end() if padding is not None else label.end()
        if start == len(text):
            return

        # In a table, "Key" often heads something else.
        needs_digit = label["api"] is not None and not (strong or arrow or label["weak"])
        needs_digit = needs_digit or (not strong and _KEY_CELL.fullmatch(label[0]) is not None)
        if not strong:
            next_label = _ASSIGNMENT.match(text, start)
            if next_label is not None and next_label["strong"] is not None:
                continue

        spaced = arrow and label["arrow"][0].isspace()
        glued = arrow and not (spaced and (padding is not None or label["api"]))
        if glued and not _PASSWORD_LABEL.match(label[0]):
            continue

        if strong or arrow:
            below = _LINE_BREAK.search(text, label.end(), start) is not None
            structure = (_STRUCTURE_BELOW if below else _STRUCTURE).match(text, start)
            if structure is not None:
                start = structure.end()
            if bar := _BAR_BELOW.match(text, start):
                while line_end := _LINE_BREAK.search(text, line_start, label.start()):
                    line_start = line_end.end()
                if text.find("|", line_start, label.start()) != -1:
                    continue
                start = bar.end()
            if start == len(text) or _LINE_BREAK.match(text, start):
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
        long_quote = _LONG_QUOTE.match(text, start)
        if long_quote is not None and long_quote.end() < len(text):
            start = long_quote.end() - 1
        quoted = _QUOTED.get(text[start])
        if quoted is None:
            placeholder = PLACEHOLDER_PATTERN.match(text, start)
            if placeholder and _PLACEHOLDER_PUNCTUATION.match(text, placeholder.end()):
                offset = placeholder.end()
                continue
        else:
            if needs_digit and start < no_digit.get(text[start], 0):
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
        if quoted is None and strong and text[start:end].casefold() in _NOT_A_SECRET:
            continue
        if strong and _COUNT_LABEL.match(label[0]) and text[start:end].isdecimal():
            continue  # max_tokens=500
        if not strong:
            # Prose can lead to another label: "api key and password: ...".
            offset = start
            candidate = text[start:end]
            if quoted is None:
                candidate = _PROSE_END.sub("", candidate.lstrip("*_~")).rstrip(":")
                if candidate.casefold() in _NOT_A_SECRET:
                    continue  # -> AccessToken | None:
            if not any(map(str.isalnum, candidate)):
                continue
            if needs_digit:
                if not any(character.isdecimal() for character in candidate):
                    if quoted is not None:
                        no_digit[text[start - 1]] = end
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
    # Before phone numbers, because "12 09 1958" could be either and the first one counts.
    yield from birth_dates(text)
    yield from _amounts(text)
    yield from _emails(text)
    yield from _phones(text)


def _amounts(text: str) -> Iterator[Match]:
    """Every number with a currency beside it.

    From left to right, a number takes the currency before it, or else the one after it. In
    "5 USD 6" the 6 comes too late for either, but it is as likely to be the amount. So it is
    hidden too, as in "| 5 | USD | 6 |" and "2024 USD: 6". In "| 5 USD | 6 |", "5 USD: 6" and
    on two lines, the 5 is clearly the amount, so the 6 must look like money itself.
    """
    currencies = _CURRENCY.finditer(text)
    upcoming = next(currencies, None)
    previous: re.Match[str] | None = None
    last = 0  # where the last amount ends
    taken = -1  # where the last currency that has a number ends
    shared = False  # whether the number after that currency can be its own just as well
    offset = 0
    while number := _NUMBER.search(text, offset):
        while upcoming is not None and upcoming.end() <= number.start():
            previous, upcoming = upcoming, next(currencies, None)
        in_code = previous is not None and previous.end() == number.start()  # "USD5"
        if _touches_word(text, number) and not in_code:
            number = _NUMBER_IN_WORD.match(text, number.start()) or number
        offset = number.end()
        # Skip a currency inside a range. In "40k$" the pattern for "US$" takes the "k" too, so
        # the next currency can start before the number ends.
        while upcoming is not None and upcoming.end() <= number.end():
            upcoming = next(currencies, None)
        # Only the first number after a currency can be its own.
        currency, previous = previous, None
        before = _currency_before(text, number, currency)
        if before is not None and currency is not None and currency.end() != taken:
            start, end = max(currency.start(), last), number.end()
            taken, shared = currency.end(), False
            if before["closed"] and text.startswith("(", max(start - 1, 0)):
                start -= 1
            if start > 0 and text[start - 1] in "+-":
                start -= 1
            if before["bracket"] and text.startswith(")", end):
                end += 1
            if (
                upcoming is not None
                and not (upcoming["symbol"] or upcoming["unclear"])
                and _SPACE_AFTER.fullmatch(text, end, upcoming.start())
                and not _BEFORE_NUMBER.match(text, upcoming.end())
            ):
                end = taken = upcoming.end()  # "$5 USD"
        elif upcoming is not None and (after := _currency_after(text, number, upcoming)):
            start, end = number.start(), upcoming.end()
            taken = end
            shared = any(after.group("cell", "line", "open")) or bool(_YEAR.fullmatch(number[0]))
            if after["open"]:
                end += 1
            if after["bracket"] and text.startswith("(", max(start - 1, 0)):
                start = max(start - 1, 0)
        elif number["inside"] or (
            before is not None
            and (
                shared
                or not any(before.group("colon", "cell", "line"))
                or (
                    _contains(_LOOKS_LIKE_MONEY, text, number)
                    # A postcode, for example.
                    and not (before["line"] and number[0].isdecimal())
                )
            )
        ):
            start, end = number.span()
        else:
            continue
        last = end
        yield Match(start, end, ValueKind.AMOUNT, Reason.AMOUNT)


def _contains(kind: re.Pattern[str], text: str, number: re.Match[str]) -> bool:
    # A very long one is no small count, and searching it could take very long.
    return len(number[0]) > 80 or kind.search(text, *number.span()) is not None


def _touches_word(text: str, number: re.Match[str]) -> bool:
    start = number.start()
    return start > 0 and text[start].isdecimal() and in_word(text[start - 1])


def _currency_before(
    text: str, number: re.Match[str], currency: re.Match[str] | None
) -> re.Match[str] | None:
    """The gap between a number and its currency before it, or None if that is not its own."""
    if currency is None or currency["name"]:
        return None
    gap = _GAP_BEFORE.fullmatch(text, currency.end(), number.start())
    if gap is None or (gap["line"] and not _contains(_LARGE, text, number)):
        return None
    if currency["unclear"] and not _contains(_LOOKS_LIKE_MONEY, text, number):
        return None
    return gap


def _currency_after(
    text: str, number: re.Match[str], currency: re.Match[str]
) -> re.Match[str] | None:
    gap = _GAP_AFTER.fullmatch(text, number.end(), max(number.end(), currency.start()))
    if gap is None:
        return None
    if currency["unclear"] and not _contains(_LOOKS_LIKE_MONEY, text, number):
        return None
    # In "iPhone15 USD 999" the 15 is part of a name.
    if gap[0] and _touches_word(text, number) and not _LARGE_IN_WORD.match(text, number.start()):
        return None
    if gap["line"] and not _contains(_LARGE, text, number):
        return None
    # "Room 5 $10" and "| 3 | USD 10 |": the currency is that of the next number.
    if (gap["cell"] or gap["line"]) and _BESIDE_NUMBER.match(text, currency.end()):
        return None
    if gap["open"] and not text.startswith(")", currency.end()):
        return None
    if currency["symbol"] and gap[0] and text[currency.end() : currency.end() + 1].isdecimal():
        return None
    return gap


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
