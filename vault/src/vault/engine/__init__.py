import re
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import replace
from itertools import chain

from contracts import PLACEHOLDER_PATTERN, CompanyTerm, ValueKind
from vault.engine._birth_dates import birth_dates
from vault.engine._literals import Literals, plain_letters
from vault.engine._mask import cover_leaks, cover_remainder, render
from vault.engine._matches import Match, Placeholders, select
from vault.engine._normalization import VisibleText, WithoutMarkdown
from vault.engine._patterns import personal_data, secrets
from vault.interfaces import Finding, Leak, MaskedDocument, Reason, RestoredAnswer

# Names a finder found, as opposed to names on the company's list.
_FOUND = frozenset({Reason.FOUND, Reason.FOUND_BY_MODEL})
# A short answer can repeat one long value. Past this length, placeholders stay as they are.
_MAX_RESTORED = 10_000_000
_PLACEHOLDER_LIKE = re.compile(
    rf"[\[\uff3b]\s*+(?i:{'|'.join(ValueKind)})(?:\s*+[_\uff3f\u2010\u2011\u2012\u2013\u2014-]\s*+|\s++)[0-9]++\s*+[\]\uff3d]"
)


def _in_original(visible: VisibleText, matches: Iterable[Match]) -> Iterator[Match]:
    previous = 0
    for match in matches:
        # One written character can read as several, so two matches can share it.
        start, end = visible.original_span(match.start, match.end)
        start = max(start, previous)
        if start < end:
            yield Match(start, end, match.kind, match.reason)
            previous = end


def _other_values(text: str, literals: Literals) -> Iterator[Match]:
    """Names, amounts, addresses and numbers, also where formatting splits them."""
    yield from literals.names(text)
    yield from personal_data(text)
    plain = WithoutMarkdown(text)
    if plain.changed:
        for match in chain(literals.names(plain.text), personal_data(plain.text)):
            yield Match(*plain.span(match.start, match.end), match.kind, match.reason)


def _birth_dates(text: str) -> Iterator[Match]:
    yield from birth_dates(text)
    plain = WithoutMarkdown(text)
    if plain.changed:
        for match in birth_dates(plain.text):
            yield Match(*plain.span(match.start, match.end), match.kind, match.reason)


class MaskingEngine:
    def mask(
        self,
        text: str,
        terms: Sequence[CompanyTerm],
        found: Sequence[CompanyTerm] = (),
        by_model: Collection[str] = (),
    ) -> MaskedDocument:
        visible = VisibleText(text)
        placeholders = Placeholders(visible.text)
        literals = Literals()
        for term in terms:
            literals.add(term.value, term.kind, Reason.COMPANY_LIST)
        for name in found:
            reason = Reason.FOUND_BY_MODEL if name.value in by_model else Reason.FOUND
            literals.add(name.value, name.kind, reason, found=True)
        # A password detected at its label is also sensitive at unlabelled occurrences.
        labelled = secrets(plain_letters(visible.text))
        secret_matches = select(visible.text, placeholders, labelled)
        for match in secret_matches:
            literals.add(visible.text[match.start : match.end], ValueKind.SECRET, match.reason)
        detected = select(
            visible.text,
            placeholders,
            chain(
                secret_matches,
                literals.secrets(visible.text),
                # Before phone numbers: "12 09 1958" could be either, and the first one counts.
                _birth_dates(visible.text),
                _other_values(visible.text, literals),
            ),
        )
        matches = list(_in_original(visible, detected))
        if not matches:
            return MaskedDocument(text, {}, found)

        # Replacing a span can expose a new word boundary in adjacent plaintext.
        for _ in range(4):
            masked, spans = render(text, matches, placeholders.names)
            masked = replace(masked, found=found)
            leaks = self.find_leaks(masked.text, masked, terms)
            if not leaks:
                return masked
            matches = cover_leaks(spans, leaks)

        # Bound rescans even if replacements keep exposing new sensitive spans.
        reserved = [visible.original_span(start, end) for start, end in placeholders.spans()]
        masked, _ = render(text, cover_remainder(text, matches, reserved), placeholders.names)
        return replace(masked, found=found)

    def find_leaks(
        self, text: str, masked: MaskedDocument, terms: Sequence[CompanyTerm]
    ) -> list[Leak]:
        literals = Literals()
        for value in masked.hidden.values():
            literals.add(
                value.original,
                value.kind,
                Reason.HIDDEN_BEFORE,
                found=value.reason in _FOUND,
            )
        for name in masked.found:
            literals.add(name.value, name.kind, Reason.FOUND, found=True)
        for term in terms:
            literals.add(term.value, term.kind, Reason.COMPANY_LIST)
        visible = VisibleText(text)
        matches = chain(
            literals.secrets(visible.text),
            secrets(plain_letters(visible.text)),
            _other_values(visible.text, literals),
        )
        return [
            Leak(match.start, match.end, match.reason, match.kind)
            for match in _in_original(
                visible, select(visible.text, Placeholders(visible.text), matches)
            )
        ]

    def restore(self, answer: str, masked: MaskedDocument, approved_text: str) -> RestoredAnswer:
        shown = {match[0] for match in _PLACEHOLDER_LIKE.finditer(approved_text)}
        chunks: list[str] = []
        warnings: list[Finding] = []
        offset = length = 0
        for match in _PLACEHOLDER_LIKE.finditer(answer):
            prefix = answer[offset : match.start()]
            name = match[0]
            value = masked.hidden.get(name)
            replacement = name
            length += len(prefix)
            if name not in shown:
                reason = (
                    Reason.UNKNOWN_PLACEHOLDER
                    if PLACEHOLDER_PATTERN.fullmatch(name)
                    else Reason.CHANGED_PLACEHOLDER
                )
                warnings.append(Finding(length, length + len(name), reason))
            elif (
                value is not None
                and value.kind != ValueKind.SECRET
                and (length + len(value.original) <= _MAX_RESTORED)
            ):
                replacement = value.original
            chunks.extend((prefix, replacement))
            length += len(replacement)
            offset = match.end()
        chunks.append(answer[offset:])
        return RestoredAnswer("".join(chunks), warnings)
