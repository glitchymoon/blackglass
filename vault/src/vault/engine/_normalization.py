from __future__ import annotations

import re
from array import array
from itertools import chain
from unicodedata import category, decomposition, normalize

_PUNCTUATION = str.maketrans(
    {
        **dict.fromkeys("\u02bc\u2018\u2019\u201a\u201b\u2039\u203a", "'"),
        # These show as a space. A password can still hold one, so only names read them as such.
        **dict.fromkeys("\u115f\u1160\u2800\u3164\uffa0", " "),
        **dict.fromkeys("\u00ab\u00bb\u201c\u201d\u201e\u201f", '"'),
    }
)


# Unicode's other characters that show as nothing.
_INVISIBLE = frozenset(
    map(
        chr,
        chain(
            (0x034F, 0x17B4, 0x17B5, 0x2065),
            range(0x180B, 0x1810),
            range(0xFE00, 0xFE10),
            range(0xFFF0, 0xFFF9),
            range(0xE0000, 0xE1000),
        ),
    )
)


def _plain(character: str) -> str | None:
    kind = category(character)
    if kind == "Cf" or character in _INVISIBLE:
        return None
    if kind == "Pd" or character == "\u2212":
        return "-"
    # Full-width, bold and similar forms of a character read the same as the plain one.
    form = decomposition(character).partition(" ")[0]
    if form in ("<super>", "<sub>"):
        # A footnote mark is not part of the word before it.
        return "^"
    if character in "\u03f2\u03f9\u3164\uffa0":
        return character  # a look-alike of C, and blanks that would become other blanks
    plain = normalize("NFKC", character)
    if form in ("<wide>", "<narrow>", "<font>", "<small>") or (
        (form == "<compat>" and plain.isalnum()) or (form == "<circle>" and plain.isalpha())
    ):
        return plain
    return character


_FORMAT: dict[int, str | None] = {}
for _point in range(128, 0x110000):
    _replacement = _plain(chr(_point))
    if _replacement != chr(_point):
        _FORMAT[_point] = _replacement
_RESIZED = {chr(point) for point, plain in _FORMAT.items() if plain is None or len(plain) != 1}
_TRANSLATION = _FORMAT | _PUNCTUATION


def normalize_visible(text: str) -> str:
    return text if text.isascii() else text.translate(_TRANSLATION)


class VisibleText:
    def __init__(self, original: str) -> None:
        self.text = original if original.isascii() else original.translate(_FORMAT)
        self._positions: array[int] | None = None
        if not _RESIZED.isdisjoint(set(original)):
            self._positions = array("I")
            for index, character in enumerate(original):
                plain = _FORMAT.get(ord(character), character)
                self._positions.extend([index] * len(plain or ""))

    def original_span(self, start: int, end: int) -> tuple[int, int]:
        if self._positions is None:
            return start, end
        return self._positions[start], self._positions[end - 1] + 1


# A run of Markdown marks, and the marks that start a quoted line.
_MARKDOWN = re.compile(r"(?<=[\r\n])[^\S\r\n]*+(?:>[^\S\r\n]*+)++|\\[*_~`.@+-]|[*_~`]++")


class WithoutMarkdown:
    """The text as Markdown shows it, so that `Acme **Corp**` reads as one name."""

    def __init__(self, text: str) -> None:
        self._positions = array("I")
        chunks: list[str] = []
        offset = 0
        for marks in _MARKDOWN.finditer(text):
            start, end = marks.span()
            shown = _shown(text[start - 1 : start], marks[0], text[end : end + 1])
            if shown is None:
                continue
            chunks.extend((text[offset:start], shown))
            self._positions.extend(range(offset, start))
            self._positions.extend([start] * len(shown))
            offset = end
        self.changed = bool(chunks)
        if self.changed:
            chunks.append(text[offset:])
            self._positions.extend(range(offset, len(text)))
        self.text = "".join(chunks) if self.changed else text

    def span(self, start: int, end: int) -> tuple[int, int]:
        """Where a part of this text is in the text with its marks."""
        return self._positions[start], self._positions[end - 1] + 1


def _shown(before: str, marks: str, after: str) -> str | None:
    """What a reader sees for these marks, or None if they are ordinary characters."""
    if ">" in marks:
        return ""
    if marks[0] == "\\":
        return marks[1]
    if before.isalnum() and after.isalnum():
        if marks.strip("_") == "" or (before.isdecimal() and after.isdecimal()):
            return None  # some_name, [COMPANY_1] and 2*3
        return "_" if "_" in marks else ""
    return None if not before.strip() and not after.strip() else ""
