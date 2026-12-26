from __future__ import annotations

from array import array
from unicodedata import category

_PUNCTUATION = str.maketrans(
    {
        **dict.fromkeys("\u02bc\u2018\u2019\u201a\u201b\u2039\u203a\uff07", "'"),
        **dict.fromkeys("\u00ab\u00bb\u201c\u201d\u201e\u201f\uff02", '"'),
    }
)
_FORMAT: dict[int, str | None] = {0x2212: "-"}
for _point in range(128, 0x110000):
    _category = category(chr(_point))
    if _category == "Cf":
        _FORMAT[_point] = None
    elif _category == "Pd":
        _FORMAT[_point] = "-"
_TRANSLATION = _FORMAT | _PUNCTUATION


def normalize_visible(text: str) -> str:
    return text if text.isascii() else text.translate(_TRANSLATION)


class VisibleText:
    def __init__(self, original: str) -> None:
        self.text = original if original.isascii() else original.translate(_FORMAT)
        self._positions: array[int] | None = None
        if len(self.text) != len(original):
            self._positions = array(
                "I",
                (
                    index
                    for index, character in enumerate(original)
                    if _FORMAT.get(ord(character), character) is not None
                ),
            )

    def original_span(self, start: int, end: int) -> tuple[int, int]:
        if self._positions is None:
            return start, end
        return self._positions[start], self._positions[end - 1] + 1
