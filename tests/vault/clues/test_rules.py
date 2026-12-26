"""The fixed phrase rules, on their own."""

import time

import pytest
from tests.fakes import samples

from vault.clues.rules import find_by_rules
from vault.interfaces import Reason

LEEDS = "the only children's hospital in Leeds"


def flagged(text: str) -> list[str]:
    return [text[finding.start : finding.end] for finding in find_by_rules(text)]


def test_demo_contract_has_exactly_the_leeds_clue() -> None:
    text = samples.read("masked.txt")

    assert flagged(text) == [LEEDS]
    assert [finding.reason for finding in find_by_rules(text)] == [Reason.ONLY_ONE]


@pytest.mark.parametrize(
    ("sentence", "clue"),
    [
        ("It is the sole distributor of tidal pumps in Norway.", None),
        ("It is the largest employer in Fenwick.", None),
        ("We are the only small business in Leeds.", None),
        ("The only bakery in Łódź is ours.", None),
        ("The only bakery in Αθήνα is ours.", None),
        ("It is the oldest bakery in the county.", None),
        ("It was the first school of glass art in the North Riding.", None),
        ("It is the second-largest dairy in Devon.", None),
        ("The only lighthouse museum on Skerry Point is ours.", None),
        ("They are the busiest ferry operator across the Solway.", None),
        ("It runs one of only three seed banks in Wales.", "one of only three seed banks in Wales"),
        ("It is Scotland's oldest distillery.", "Scotland's oldest distillery"),
        ("It is the UK's only salt museum.", "the UK's only salt museum"),
        ("It is Fenwick\u2019s largest employer.", "Fenwick\u2019s largest employer"),
        ("It is the only\nchildren's hospital in\nLeeds.", None),
    ],
)
def test_claims_that_single_someone_out_are_flagged(sentence: str, clue: str | None) -> None:
    [found] = flagged(sentence)

    if clue:
        assert found == clue
    else:
        assert found.lower().startswith("the ")
        assert sentence.removesuffix(" is ours.").rstrip(".").endswith(found.split()[-1])


@pytest.mark.parametrize(
    "sentence",
    [
        "The only remedy of the Customer is set out in Clause 4.",
        "This is the sole remedy available in Contract claims.",
        "The first payment is due in Leeds on signature.",
        "Invoices are sent on the first day of March.",
        "Fees are due on the first business day in April.",
        "The first anniversary of the Effective Date applies.",
        "The only obligation of [COMPANY_2] in England is to deliver.",
        "Changes take effect on the first Monday in April.",
        "The last instalment falls due in June.",
        "It acts at the Supplier's sole discretion.",
        "This is the Customer\u2019s only option.",
        "Each bears the Buyer's first costs.",
        "Fees are the only amounts described in Schedule 2.",
        "The only goods listed in Appendix A are covered.",
        "Payment is the first thing due in January.",
        "The only way to cancel is in writing.",
        "[COMPANY_1] may not leave early.",
        "The first payments are made in London.",
        "The only copies are held in London.",
        "It's only fair to say so.",
        "That\u2019s the first thing we agreed.",
        "The company's only office is shared.",
        "The second part is due only if the new ward opens on time.",
    ],
)
def test_ordinary_contract_wording_is_not_flagged(sentence: str) -> None:
    assert flagged(sentence) == []


@pytest.mark.parametrize(
    "text",
    [
        "the only " * 111_112,
        "the only a b c d e f g in " * 40_000,
        "one of only two " * 62_500,
        "the only" + " " * 1_000_000 + "in Leeds",
        "the only x in " + "Ab " * 333_000,
        "A's only " * 111_112,
        "a" * 1_000_000,
    ],
    ids=["triggers", "long gaps", "one of", "spaces", "capitals", "owners", "one word"],
)
def test_a_megabyte_of_hostile_text_does_not_run_away(text: str) -> None:
    started = time.monotonic()

    for _ in find_by_rules(text):
        pass

    assert time.monotonic() - started < 2
