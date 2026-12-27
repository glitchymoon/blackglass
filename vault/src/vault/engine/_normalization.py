from __future__ import annotations

from array import array
from unicodedata import category, decomposition, normalize

_PUNCTUATION = str.maketrans(
    {
        **dict.fromkeys("\u02bc\u2018\u2019\u201a\u201b\u2039\u203a", "'"),
        **dict.fromkeys("\u00ab\u00bb\u201c\u201d\u201e\u201f", '"'),
    }
)


def _plain(character: str) -> str | None:
    kind = category(character)
    if kind == "Cf":
        return None
    if kind == "Pd" or character == "\u2212":
        return "-"
    # Full-width, bold and similar forms of a character read the same as the plain one.
    form = decomposition(character).partition(" ")[0]
    if form in ("<super>", "<sub>"):
        # A footnote mark is not part of the word before it.
        return "^"
    plain = normalize("NFKC", character)
    if form in ("<wide>", "<narrow>", "<font>", "<small>") or (
        form == "<compat>" and plain.isalnum()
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
