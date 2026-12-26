from bisect import bisect_right
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from contracts import ValueKind
from vault.engine._literals import value_key
from vault.engine._matches import Match
from vault.interfaces import HiddenValue, Leak, MaskedDocument


@dataclass(frozen=True, slots=True)
class MaskSpan:
    start: int
    end: int
    source: Match


def render(
    text: str, matches: Sequence[Match], reserved: set[str]
) -> tuple[MaskedDocument, list[MaskSpan]]:
    numbers: Counter[ValueKind] = Counter()
    names: dict[tuple[ValueKind, str], str] = {}
    hidden: dict[str, HiddenValue] = {}
    chunks: list[str] = []
    spans: list[MaskSpan] = []
    source_end = output_end = 0
    for match in matches:
        original = text[match.start : match.end]
        key = (match.kind, value_key(original, match.kind))
        name = names.get(key)
        if name is None:
            while True:
                numbers[match.kind] += 1
                name = f"[{match.kind}_{numbers[match.kind]}]"
                if name not in reserved:
                    break
            names[key] = name
            hidden[name] = HiddenValue(original, match.kind, match.reason)
        chunks.extend((text[source_end : match.start], name))
        output_start = output_end + match.start - source_end
        output_end = output_start + len(name)
        spans.append(MaskSpan(output_start, output_end, match))
        source_end = match.end
    chunks.append(text[source_end:])
    return MaskedDocument("".join(chunks), hidden), spans


def cover_leaks(spans: Sequence[MaskSpan], leaks: Sequence[Leak]) -> list[Match]:
    ends = [span.end for span in spans]
    replacements = [span.source for span in spans]
    additions: list[Match] = []

    def delta(preceding: int) -> int:
        if preceding == 0:
            return 0
        span = spans[preceding - 1]
        return span.source.end - span.end

    for leak in leaks:
        offset = leak.start
        index = bisect_right(ends, offset)
        # Keep already hidden originals independently detectable at approval.
        while index < len(spans) and spans[index].start < leak.end:
            span = spans[index]
            shift = delta(index)
            if offset < span.start:
                additions.append(Match(offset + shift, span.start + shift, leak.kind, leak.reason))
            if leak.kind == ValueKind.SECRET and span.source.kind != ValueKind.SECRET:
                replacements[index] = Match(
                    span.source.start, span.source.end, ValueKind.SECRET, leak.reason
                )
            offset = span.end
            index += 1
        if offset < leak.end:
            shift = delta(index)
            additions.append(Match(offset + shift, leak.end + shift, leak.kind, leak.reason))
    return sorted(replacements + additions, key=lambda match: match.start)


def cover_remainder(
    text: str, matches: list[Match], literals: Sequence[tuple[int, int]]
) -> list[Match]:
    winner = min(matches, key=lambda match: match.kind != ValueKind.SECRET)
    covered = sorted([(match.start, match.end) for match in matches] + list(literals))
    additions: list[Match] = []
    offset = 0
    for start, end in covered:
        if offset < start:
            additions.append(Match(offset, start, winner.kind, winner.reason))
        offset = max(offset, end)
    if offset < len(text):
        additions.append(Match(offset, len(text), winner.kind, winner.reason))
    return sorted(matches + additions, key=lambda match: match.start)
