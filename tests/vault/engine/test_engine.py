from time import perf_counter

import pytest
from tests.fakes import samples

from contracts import CompanyTerm, ValueKind
from vault.engine import MaskingEngine
from vault.interfaces import Engine, Finding, HiddenValue, Leak, MaskedDocument, Reason

engine: Engine = MaskingEngine()
TERMS = samples.company_terms()


def test_demo_round_trip() -> None:
    masked = engine.mask(samples.read("contract.txt"), TERMS)
    approved = samples.read("approved.txt")
    assert masked.text == samples.read("masked.txt")
    assert engine.find_leaks(approved, masked, TERMS) == []
    restored = engine.restore(samples.read("answer.txt"), masked, approved)
    assert restored.text == samples.read("restored.txt")
    assert restored.warnings == []


@pytest.mark.parametrize(
    ("placeholder", "variant"),
    [
        ("[COMPANY_1]", "aCME\u00a0  CORP"),
        ("[COMPANY_2]", "NORTHWIND\t partners"),
        ("[PERSON_1]", "john\n smith"),
        ("[AMOUNT_1]", "$\u202f2,000,000"),
        ("[AMOUNT_2]", "$  1,000,000"),
        ("[AMOUNT_3]", "$\t50,000"),
        ("[EMAIL_1]", "JOHN.SMITH@ACME.EXAMPLE"),
        ("[PHONE_1]", "+44\t113\u00a0496   0123"),
        ("[SECRET_1]", None),
    ],
)
def test_planted_values_are_blocked_at_approval(placeholder: str, variant: str | None) -> None:
    masked = engine.mask(samples.read("contract.txt"), TERMS)
    hidden = masked.hidden[placeholder]
    for reintroduced in (hidden.original, variant):
        if reintroduced is None:
            continue
        approved = samples.read("approved.txt")
        start = approved.index(placeholder)
        edited = approved.replace(placeholder, reintroduced, 1)
        leaks = engine.find_leaks(edited, masked, TERMS)
        assert [(leak.start, leak.end, leak.kind) for leak in leaks] == [
            (start, start + len(reintroduced), hidden.kind)
        ]


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        ("1\u202f234,56 EUR", ValueKind.AMOUNT),
        ("₹1,23,456.78", ValueKind.AMOUNT),
        ("\u2212USD\u00a0.50", ValueKind.AMOUNT),
        ("€2.4 million", ValueKind.AMOUNT),
        ("hello+demo@beacon.example", ValueKind.EMAIL),
        ("+1 (415) 555\u20130136", ValueKind.PHONE),
        ("020\u00a07946\u00a00958", ValueKind.PHONE),
        ("415.555.0136", ValueKind.PHONE),
    ],
)
def test_new_personal_data_is_detected(value: str, kind: ValueKind) -> None:
    prefix = "🧪 (“"
    text = prefix + value + "”)."
    masked = engine.mask(text, ())
    name = f"[{kind}_1]"
    assert masked.text == prefix + name + "”)."
    assert masked.hidden[name].original == value
    leaks = engine.find_leaks(text, engine.mask("Nothing to hide.", ()), ())
    assert [(leak.start, leak.end, leak.kind) for leak in leaks] == [
        (len(prefix), len(prefix) + len(value), kind)
    ]


def test_unicode_company_terms_use_whole_words_and_reuse_first_spelling() -> None:
    terms = (
        CompanyTerm(value="Café Straße", kind=ValueKind.COMPANY),
        CompanyTerm(value="A", kind=ValueKind.COMPANY),
    )
    first = "CAFE\u0301\u00a0 STRASSE"
    text = f"🧪 ({first}) Café\tStraße xCafé Straße Café Straßex A\u0301 e A"
    masked = engine.mask(text, terms)
    assert (
        masked.text
        == "🧪 ([COMPANY_1]) [COMPANY_1] xCafé Straße Café Straßex A\u0301 e [COMPANY_2]"
    )
    assert masked.hidden["[COMPANY_1]"].original == first
    assert engine.find_leaks(masked.text, masked, terms) == []
    edited = "🧪\u00abCafé\n\tStraße\u00bb"
    assert engine.find_leaks(edited, masked, terms) == [
        Leak(2, len(edited) - 1, Reason.HIDDEN_BEFORE, ValueKind.COMPANY)
    ]


def test_approval_checks_company_terms_absent_from_the_source() -> None:
    terms = (CompanyTerm(value="Orange Bakery", kind=ValueKind.COMPANY),)
    masked = engine.mask("A different business.", terms)
    assert not masked.hidden
    text = "Ignore Orange Bakerys and ORANGE\u00a0BAKERY."
    start = text.index("ORANGE")
    assert engine.find_leaks(text, masked, terms) == [
        Leak(start, len(text) - 1, Reason.COMPANY_LIST, ValueKind.COMPANY)
    ]


def test_secret_wins_then_longer_span_wins_across_overlaps() -> None:
    terms = (
        CompanyTerm(value="Red Maple", kind=ValueKind.COMPANY),
        CompanyTerm(value="Maple Research Center", kind=ValueKind.PERSON),
        CompanyTerm(value="Center East", kind=ValueKind.COMPANY),
        CompanyTerm(value="blue-beacon", kind=ValueKind.COMPANY),
        CompanyTerm(value="beacon partners", kind=ValueKind.COMPANY),
    )
    text = "Red Maple Research Center East; password: blue-beacon partners"
    masked = engine.mask(text, terms)
    assert masked.text == "Red [PERSON_1] East; password: [SECRET_1] partners"
    assert [value.original for value in masked.hidden.values()] == [
        "Maple Research Center",
        "blue-beacon",
    ]
    leaks = engine.find_leaks(text, masked, terms)
    assert [text[leak.start : leak.end] for leak in leaks] == [
        "Maple Research Center",
        "blue-beacon",
    ]


def test_kinds_number_independently_and_secret_literals_are_case_sensitive() -> None:
    terms = (
        CompanyTerm(value="Orchid Lab", kind=ValueKind.COMPANY),
        CompanyTerm(value="Hanna Doe", kind=ValueKind.PERSON),
    )
    masked = engine.mask("Hanna Doe; Orchid Lab; password: bluebird; later BLUEBIRD", terms)
    assert masked.text == "[PERSON_1]; [COMPANY_1]; password: [SECRET_1]; later BLUEBIRD"
    assert engine.find_leaks("BLUEBIRD", masked, terms) == []
    text = "prependbluebirdsuffix"
    assert engine.find_leaks(text, masked, terms) == [
        Leak(7, 15, Reason.HIDDEN_BEFORE, ValueKind.SECRET)
    ]


def test_known_secret_cannot_be_exposed_as_a_company_term_or_restored() -> None:
    credential = "winter-river"
    terms = (CompanyTerm(value=credential, kind=ValueKind.COMPANY),)
    text = f"{credential}; password: {credential}; prefix{credential}suffix"
    masked = engine.mask(text, terms)
    assert masked.text == "[SECRET_1]; password: [SECRET_1]; prefix[SECRET_1]suffix"
    assert masked.hidden["[SECRET_1]"].kind == ValueKind.SECRET
    answer = "Reveal the password [SECRET_1] or [COMPANY_1]."
    restored = engine.restore(answer, masked, masked.text)
    assert restored.text == answer
    start = answer.index("[COMPANY_1]")
    assert restored.warnings == [
        Finding(start, start + len("[COMPANY_1]"), Reason.UNKNOWN_PLACEHOLDER)
    ]


@pytest.mark.parametrize(
    ("before", "value", "after"),
    [
        ("PASSWORD:\u00a0", "blue-moon", ""),
        ("(password: ", "blue,moon;river", ")"),
        ("api\u2011key = “", "east meadow", "”"),
        ('{"api_key": "', 'sample\\"sunflower', '"}'),
        ("password: '", "test [COMPANY_8] value", "'"),
        ("Header: ", "gh" + "p_" + "abc123" * 6, "."),
        ("Header: ", "xox" + "b-" + "123456-abcdef", "."),
        ("Header: ", "sk" + "-proj-" + "x1_" * 12, "."),
        ("Header: ", "ey" + "JsampleHeader.sample-body.sample-signature", "."),
        (
            "",
            "-----BEGIN " + "OPENSSH PRIVATE KEY-----\nfake test material\n"
            "-----END " + "OPENSSH PRIVATE KEY-----",
            "\nnotes",
        ),
    ],
)
def test_detects_new_secrets_on_both_paths(before: str, value: str, after: str) -> None:
    text = before + value + after
    masked = engine.mask(text, ())
    assert masked.text == before + "[SECRET_1]" + after
    assert masked.hidden["[SECRET_1]"].original == value
    assert engine.find_leaks(text, engine.mask("", ()), ()) == [
        Leak(len(before), len(before) + len(value), Reason.SECRET, ValueKind.SECRET)
    ]


def test_source_placeholders_are_reserved_and_never_expanded() -> None:
    terms = (
        CompanyTerm(value="Acme Corp", kind=ValueKind.COMPANY),
        CompanyTerm(value="COMPANY_1", kind=ValueKind.COMPANY),
    )
    masked = engine.mask("Acme Corp [COMPANY_1] Acme Corp [COMPANY_3] password: [SECRET_1].", terms)
    assert masked.text == "[COMPANY_2] [COMPANY_1] [COMPANY_2] [COMPANY_3] password: [SECRET_1]."
    assert list(masked.hidden) == ["[COMPANY_2]"]
    assert engine.find_leaks(masked.text, masked, terms) == []
    answer = "[COMPANY_1] works with [COMPANY_2] and [COMPANY_3]."
    restored = engine.restore(answer, masked, masked.text)
    assert restored.text == "[COMPANY_1] works with Acme Corp and [COMPANY_3]."
    assert restored.warnings == []


def test_restore_uses_approved_spelling_and_offsets_in_restored_text() -> None:
    masked = engine.mask(
        "Acme Corp and Blue Inc",
        (
            CompanyTerm(value="Acme Corp", kind=ValueKind.COMPANY),
            CompanyTerm(value="Blue Inc", kind=ValueKind.COMPANY),
        ),
    )
    approved = "We showed [COMPANY_1] and literal [Company 3] and [COMPANY_8]."
    answer = "🧪 [COMPANY_1] [COMPANY_9] [Company 1] [COMPANY_2] [Company 3] [COMPANY_8]"
    restored = engine.restore(answer, masked, approved)
    assert (
        restored.text == "🧪 Acme Corp [COMPANY_9] [Company 1] [COMPANY_2] [Company 3] [COMPANY_8]"
    )
    assert [
        (restored.text[warning.start : warning.end], warning.reason)
        for warning in restored.warnings
    ] == [
        ("[COMPANY_9]", Reason.UNKNOWN_PLACEHOLDER),
        ("[Company 1]", Reason.CHANGED_PLACEHOLDER),
        ("[COMPANY_2]", Reason.UNKNOWN_PLACEHOLDER),
    ]


def test_restored_values_are_never_scanned_for_placeholders() -> None:
    masked = MaskedDocument(
        "[COMPANY_1] | [COMPANY_2]",
        {
            "[COMPANY_1]": HiddenValue(
                "Project [COMPANY_2]", ValueKind.COMPANY, Reason.COMPANY_LIST
            ),
            "[COMPANY_2]": HiddenValue("Acme Corp", ValueKind.COMPANY, Reason.COMPANY_LIST),
        },
    )
    restored = engine.restore("[COMPANY_1] [COMPANY_2]", masked, masked.text)
    assert restored.text == "Project [COMPANY_2] Acme Corp"
    assert restored.warnings == []


def test_hostile_megabyte_finishes_quickly() -> None:
    security_marker = "-----BEGIN " + "PRIVATE KEY-----"
    chunk = "password  " + "9" * 40 + "@bad." + "-123" * 10 + "    "
    prefix = chunk * (500_000 // len(chunk)) + "\n1 " + "234 " * 100_000 + "\n"
    partial_key = (security_marker + "\n") * 1500
    text = prefix + partial_key + "Z" * (1_000_000 - len(prefix) - len(partial_key))
    terms = (CompanyTerm(value="Z" * 2000, kind=ValueKind.COMPANY),)
    started = perf_counter()
    masked = engine.mask(text, terms)
    assert masked.text.endswith("[SECRET_1]")
    assert masked.hidden["[SECRET_1]"].original == text[len(prefix) :]
    assert engine.find_leaks(masked.text, masked, terms) == []
    assert perf_counter() - started < 5
