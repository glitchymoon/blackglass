from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Segment:
    text: str
    marks: str
    """CSS classes of every highlight that covers this piece, or nothing."""


def highlight(text: str, spans: Iterable[tuple[int, int, str]]) -> list[Segment]:
    """Cut `text` wherever a `(start, end, mark)` span begins or ends.

    Spans may overlap, be unsorted or reach outside the text. The pieces always join back to
    exactly `text`.
    """
    changes: defaultdict[int, Counter[str]] = defaultdict(Counter)
    for start, end, mark in spans:
        first = _boundary(text, start)
        last = _boundary(text, end)
        if first < last:
            changes[first][mark] += 1
            changes[last][mark] -= 1

    segments: list[Segment] = []
    active: Counter[str] = Counter()
    position = 0
    for cut in sorted({*changes, len(text)}):
        if cut > position:
            segments.append(Segment(text[position:cut], " ".join(sorted(+active))))
            position = cut
        active.update(changes.get(cut, {}))
    return segments


def _boundary(text: str, offset: int) -> int:
    offset = min(max(offset, 0), len(text))
    # A browser reads CRLF as one line break, but as two if a tag comes between them.
    if 0 < offset < len(text) and text[offset - 1] == "\r" and text[offset] == "\n":
        return offset - 1
    return offset
