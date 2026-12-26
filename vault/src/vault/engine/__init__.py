import re
from collections import Counter
from collections.abc import Sequence
from itertools import chain

from contracts import PLACEHOLDER_PATTERN, CompanyTerm, ValueKind
from vault.engine._literals import Literals, value_key
from vault.engine._matches import Placeholders, select
from vault.engine._patterns import personal_data, secrets
from vault.interfaces import Finding, HiddenValue, Leak, MaskedDocument, Reason, RestoredAnswer

_PLACEHOLDER_LIKE = re.compile(
    rf"\[\s*+(?i:{'|'.join(ValueKind)})(?:\s*+[_\u2010\u2011\u2012\u2013\u2014-]\s*+|\s++)[0-9]++\s*+\]"
)


class MaskingEngine:
    def mask(self, text: str, terms: Sequence[CompanyTerm]) -> MaskedDocument:
        placeholders = Placeholders(text)
        literals = Literals()
        for term in terms:
            literals.add(term.value, term.kind, Reason.COMPANY_LIST)
        # A password detected at its label is also sensitive at unlabelled occurrences.
        secret_matches = list(select(text, placeholders, secrets(text)))
        for match in secret_matches:
            literals.add(text[match.start : match.end], ValueKind.SECRET, match.reason)
        matches = select(
            text, placeholders, chain(secret_matches, literals.find(text), personal_data(text))
        )

        numbers: Counter[ValueKind] = Counter()
        names: dict[tuple[ValueKind, str], str] = {}
        hidden: dict[str, HiddenValue] = {}
        chunks: list[str] = []
        offset = 0
        for match in matches:
            original = text[match.start : match.end]
            key = (match.kind, value_key(original, match.kind))
            name = names.get(key)
            if name is None:
                while True:
                    numbers[match.kind] += 1
                    name = f"[{match.kind}_{numbers[match.kind]}]"
                    if name not in placeholders.names:
                        break
                names[key] = name
                hidden[name] = HiddenValue(original, match.kind, match.reason)
            chunks.extend((text[offset : match.start], name))
            offset = match.end
        chunks.append(text[offset:])
        return MaskedDocument("".join(chunks), hidden)

    def find_leaks(
        self, text: str, masked: MaskedDocument, terms: Sequence[CompanyTerm]
    ) -> list[Leak]:
        literals = Literals()
        for value in masked.hidden.values():
            literals.add(value.original, value.kind, Reason.HIDDEN_BEFORE)
        for term in terms:
            literals.add(term.value, term.kind, Reason.COMPANY_LIST)
        matches = chain(literals.find(text), secrets(text), personal_data(text))
        return [
            Leak(match.start, match.end, match.reason, match.kind)
            for match in select(text, Placeholders(text), matches)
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
