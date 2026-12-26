import re
from collections.abc import Sequence
from itertools import chain

from contracts import PLACEHOLDER_PATTERN, CompanyTerm, ValueKind
from vault.engine._literals import Literals
from vault.engine._mask import cover_leaks, cover_remainder, render
from vault.engine._matches import Match, Placeholders, select
from vault.engine._normalization import VisibleText
from vault.engine._patterns import personal_data, secrets
from vault.interfaces import Finding, Leak, MaskedDocument, Reason, RestoredAnswer

_PLACEHOLDER_LIKE = re.compile(
    rf"\[\s*+(?i:{'|'.join(ValueKind)})(?:\s*+[_\u2010\u2011\u2012\u2013\u2014-]\s*+|\s++)[0-9]++\s*+\]"
)


class MaskingEngine:
    def mask(self, text: str, terms: Sequence[CompanyTerm]) -> MaskedDocument:
        visible = VisibleText(text)
        placeholders = Placeholders(visible.text)
        literals = Literals()
        for term in terms:
            literals.add(term.value, term.kind, Reason.COMPANY_LIST)
        # A password detected at its label is also sensitive at unlabelled occurrences.
        secret_matches = list(select(visible.text, placeholders, secrets(visible.text)))
        for match in secret_matches:
            literals.add(visible.text[match.start : match.end], ValueKind.SECRET, match.reason)
        detected = select(
            visible.text,
            placeholders,
            chain(secret_matches, literals.find(visible.text), personal_data(visible.text)),
        )
        matches = [
            Match(*visible.original_span(match.start, match.end), match.kind, match.reason)
            for match in detected
        ]
        if not matches:
            return MaskedDocument(text, {})

        # Replacing a span can expose a new word boundary in adjacent plaintext.
        for _ in range(4):
            masked, spans = render(text, matches, placeholders.names)
            leaks = self.find_leaks(masked.text, masked, terms)
            if not leaks:
                return masked
            matches = cover_leaks(spans, leaks)

        # Bound rescans even if replacements keep exposing new sensitive spans.
        reserved = [visible.original_span(start, end) for start, end in placeholders.spans()]
        masked, _ = render(text, cover_remainder(text, matches, reserved), placeholders.names)
        return masked

    def find_leaks(
        self, text: str, masked: MaskedDocument, terms: Sequence[CompanyTerm]
    ) -> list[Leak]:
        literals = Literals()
        for value in masked.hidden.values():
            literals.add(value.original, value.kind, Reason.HIDDEN_BEFORE)
        for term in terms:
            literals.add(term.value, term.kind, Reason.COMPANY_LIST)
        visible = VisibleText(text)
        matches = chain(
            literals.find(visible.text), secrets(visible.text), personal_data(visible.text)
        )
        return [
            Leak(*visible.original_span(match.start, match.end), match.reason, match.kind)
            for match in select(visible.text, Placeholders(visible.text), matches)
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
            elif value is not None and value.kind != ValueKind.SECRET:
                replacement = value.original
            chunks.extend((prefix, replacement))
            length += len(replacement)
            offset = match.end()
        chunks.append(answer[offset:])
        return RestoredAnswer("".join(chunks), warnings)
