"""Fixed phrase rules for claims that single someone out, such as "the only ... in Leeds".

Every repeat in these patterns is bounded, so hostile text cannot make them run away.
"""

import re
from collections.abc import Iterator

from vault.interfaces import Finding, Reason

_WORD = r"[\w&'\u2019-]{1,30}"
# Capitalised, so that "in full" or "in advance" is not read as a place.
_CAPITAL = "A-Z" + "".join(chr(n) for n in range(0xC0, 0x530) if chr(n).isupper())
_NAME = rf"[{_CAPITAL}][\w'\u2019-]{{0,30}}"
_RANK = (
    r"(?:(?:second|third|fourth|fifth)[ -])?"
    r"(?:only|sole|first|last|largest|biggest|smallest|oldest|newest|tallest|longest|busiest"
    r"|leading)"
)
_PLACE = (
    rf"(?:(?:the\s{{1,4}})?(?P<place>{_NAME})(?:[ \t]{_NAME}){{0,3}}"
    r"|the\s{1,4}(?:world|country|region|county|city|town|area|state)\b)"
)

_PATTERNS = (
    # "the only children's hospital in Leeds", "one of only three ... in Kent"
    re.compile(
        rf"\b(?i:the\s{{1,4}}{_RANK}|one\s{{1,4}}of\s{{1,4}}(?:only|just)\s{{1,4}}{_WORD})\b"
        rf"(?P<what>(?:\s{{1,4}}{_WORD}){{1,7}}?)\s{{1,4}}(?:in|on|of|across)\s{{1,4}}{_PLACE}"
    ),
    # "Scotland's oldest distillery", "the UK's only ..."
    re.compile(
        rf"\b(?:[Tt]he\s{{1,4}})?(?P<owner>{_NAME})(?<=['\u2019]s)\s{{1,4}}(?i:{_RANK})"
        rf"(?P<what>(?:\s{{1,4}}{_WORD}){{1,3}})"
    ),
)

# Ordinary contract wording: "the only remedy", "the first day of March".
_ORDINARY_THING = re.compile(
    r"(?:amendment|anniversary|breach|change|charge|clause|copy|cost|date|day|delivery"
    r"|discretion|draft|event|exception|expense|fee|instalment|installment|instance|invoice"
    r"|liability|meeting|month|notice|obligation|occasion|option|paragraph|part|party|payment"
    r"|period|purpose|quarter|reason|recourse|remedies|remedy|renewal|request|right|schedule"
    r"|section|sentence|step|term|time|way|week|working|year)s?|copies"
)
_ORDINARY_PLACE = re.compile(
    r"agreement|annex|appendix|business|charges|clause|commencement|contract|deed|deliverables"
    r"|effective|fees|goods|order|paragraph|part|party|parties|price|schedule|section|services"
    r"|software|statement|term|work|year"
    r"|january|february|march|april|may|june|july|august|september|october|november|december"
    r"|monday|tuesday|wednesday|thursday|friday|saturday|sunday"
)
# A role in the contract ("Supplier's sole discretion") or a contraction ("It's only fair"),
# neither of which says who someone is.
_NOT_AN_OWNER = re.compile(
    r"(?:buyer|client|company|consultant|contractor|customer|employee|employer|landlord|licensee"
    r"|licensor|party|provider|purchaser|recipient|seller|supplier|tenant|vendor"
    r"|he|here|it|let|she|that|there|what|who)['\u2019]s"
)


def find_by_rules(text: str) -> Iterator[Finding]:
    for pattern in _PATTERNS:
        for match in pattern.finditer(text):
            if not _is_ordinary(match.groupdict()):
                yield Finding(match.start(), match.end(), Reason.ONLY_ONE)


def _is_ordinary(groups: dict[str, str | None]) -> bool:
    things = (groups.get("what") or "").lower().split()
    place = (groups.get("place") or "").lower()
    owner = (groups.get("owner") or "").lower()
    return bool(
        any(map(_ORDINARY_THING.fullmatch, things))
        or _ORDINARY_PLACE.fullmatch(place)
        or _NOT_AN_OWNER.fullmatch(owner)
    )
