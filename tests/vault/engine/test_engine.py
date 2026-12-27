from hashlib import sha256
from time import perf_counter

import pytest
from tests.fakes import samples

from contracts import PLACEHOLDER_PATTERN, CompanyTerm, ValueKind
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
        ("2 million dollars", ValueKind.AMOUNT),
        ("50 thousand pounds", ValueKind.AMOUNT),
        ("16 rupees", ValueKind.AMOUNT),
        ("Rs. 5,00,000", ValueKind.AMOUNT),
        ("Rs 500", ValueKind.AMOUNT),
        ("hello+demo@beacon.example", ValueKind.EMAIL),
        ("+1 (415) 555\u20130136", ValueKind.PHONE),
        ("020\u00a07946\u00a00958", ValueKind.PHONE),
        ("415.555.0136", ValueKind.PHONE),
        ("01 23 45 67 89", ValueKind.PHONE),
        ("+33 1 23 45 67 89", ValueKind.PHONE),
        ("98765 43210", ValueKind.PHONE),
        ("+91 98765 43210", ValueKind.PHONE),
        ("+44(0)20 7946 0958", ValueKind.PHONE),
        ("john\uff20zeta.example", ValueKind.EMAIL),
        ("$2mn", ValueKind.AMOUNT),
        ("\uff042,000,000", ValueKind.AMOUNT),
        ("$2 trillion", ValueKind.AMOUNT),
        ("$2-3 million", ValueKind.AMOUNT),
        ("2 to 3 million euros", ValueKind.AMOUNT),
        ("$2 to 3 million", ValueKind.AMOUNT),
        ("S$3,000,000", ValueKind.AMOUNT),
        ("SGD 4,000,000", ValueKind.AMOUNT),
        ("USD: 2,000,000", ValueKind.AMOUNT),
        ("USD\n2,000,000", ValueKind.AMOUNT),
        ("2,000,000\nUSD", ValueKind.AMOUNT),
        ("CHF 2'000'000", ValueKind.AMOUNT),
        ("\u20b95cr", ValueKind.AMOUNT),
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


@pytest.mark.parametrize(
    ("listed", "variant"),
    [
        ("Zoë O'Neil", "Zoë O\u2019Neil"),
        ("Dash-Labs", "Dash\u2011Labs"),
        ("Dash-Labs", "Dash\u2013Labs"),
        ('The "Pine" Group', "The \u201cPine\u201d Group"),
        ("Acme Corp", "Ac\u00adme Corp"),
        ("Acme Corp", "Acme\u200b Corp"),
        ("Acme Corp", "A\u200cc\u200dm\ufeffe\u2060\u2066 Corp"),
        ("Acme Corp", "Acme\U000e0001 Corp"),
    ],
)
def test_company_and_hidden_values_match_typography_and_format_characters(
    listed: str, variant: str
) -> None:
    terms = (CompanyTerm(value=listed, kind=ValueKind.COMPANY),)
    text = f"🧪 {variant}; {listed}"
    masked = engine.mask(text, terms)
    assert masked.text == "🧪 [COMPANY_1]; [COMPANY_1]"
    assert masked.hidden["[COMPANY_1]"].original == variant
    assert engine.find_leaks(text, masked, ()) == [
        Leak(2, 2 + len(variant), Reason.HIDDEN_BEFORE, ValueKind.COMPANY),
        Leak(4 + len(variant), len(text), Reason.HIDDEN_BEFORE, ValueKind.COMPANY),
    ]


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        ("test\u200buser@exam\ufeffple.example", ValueKind.EMAIL),
        ("Rs.\u200d 5,00,\u00ad000", ValueKind.AMOUNT),
        ("+1 (415) 555\u2011\u20600136", ValueKind.PHONE),
    ],
)
def test_invisible_characters_do_not_break_detected_values(value: str, kind: ValueKind) -> None:
    text = f"🧪 “{value}”."
    name = f"[{kind}_1]"
    masked = engine.mask(text, ())
    assert masked.text == f"🧪 “{name}”."
    assert masked.hidden[name].original == value
    assert engine.restore(masked.text, masked, masked.text).text == text
    leaks = engine.find_leaks(text, engine.mask("", ()), ())
    assert [(leak.start, leak.end, leak.kind) for leak in leaks] == [(3, 3 + len(value), kind)]


def test_overlaps_are_hidden_whole_and_a_secret_stays_separate() -> None:
    terms = (
        CompanyTerm(value="Red Maple", kind=ValueKind.COMPANY),
        CompanyTerm(value="Maple Research Center", kind=ValueKind.PERSON),
        CompanyTerm(value="Center East", kind=ValueKind.COMPANY),
        CompanyTerm(value="blue-beacon", kind=ValueKind.COMPANY),
        CompanyTerm(value="beacon partners", kind=ValueKind.COMPANY),
    )
    text = "Red Maple Research Center East; password: blue-beacon partners"
    masked = engine.mask(text, terms)
    assert masked.text == "[PERSON_1]; password: [SECRET_1] [COMPANY_1]"
    assert [value.original for value in masked.hidden.values()] == [
        "Red Maple Research Center East",
        "blue-beacon",
        "partners",
    ]
    leaks = engine.find_leaks(text, masked, terms)
    assert [text[leak.start : leak.end] for leak in leaks] == [
        "Red Maple Research Center East",
        "blue-beacon",
        "partners",
    ]


FORMATS = ("_{}_", "__{}__", "*{}*", "**{}**", "`{}`", "|{}|", "~~{}~~", "# {}", "[{}](x)")


@pytest.mark.parametrize("form", FORMATS)
@pytest.mark.parametrize(
    ("value", "kind"),
    [
        ("Acme Corp", ValueKind.COMPANY),
        ("john@zeta.example", ValueKind.EMAIL),
        ("+1 555 010 1234", ValueKind.PHONE),
        ("$2,000,000", ValueKind.AMOUNT),
        ("2 million euros", ValueKind.AMOUNT),
        ("gh" + "p_" + "abc123" * 6, ValueKind.SECRET),
    ],
)
def test_formatting_never_hides_a_value_from_the_engine(
    value: str, kind: ValueKind, form: str
) -> None:
    terms = (CompanyTerm(value="Acme Corp", kind=ValueKind.COMPANY),)
    text = form.format(value)
    assert engine.mask(text, terms).text == form.format(f"[{kind}_1]")
    [leak] = engine.find_leaks(text, engine.mask("", ()), terms)
    assert text[leak.start : leak.end] == value


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Acme Corp\u00b9 and Acme Corp\u2122", "[COMPANY_1]\u00b9 and [COMPANY_1]\u2122"),
        ("\uff21\uff43\uff4d\uff45 \uff23\uff4f\uff52\uff50", "[COMPANY_1]"),
        ("\U0001d400\U0001d41c\U0001d426\U0001d41e Corp", "[COMPANY_1]"),
        ("\u0410cme Corp", "[COMPANY_1]"),
        ("\u4e0eAcme Corp\u7b7e\u8ba2", "\u4e0e[COMPANY_1]\u7b7e\u8ba2"),
        ("\u4e0e\u534e\u4e3a\u7b7e\u8ba2", "\u4e0e[COMPANY_1]\u7b7e\u8ba2"),
        ("\u0648Acme Corp", "\u0648[COMPANY_1]"),
        ("Finch Labs of\ufb01ce", "[COMPANY_1] of\ufb01ce"),
        ("\ufb01nch labs", "[COMPANY_1]"),
        ("Acme Corps, xAcme Corp", "Acme Corps, xAcme Corp"),
    ],
)
def test_company_names_match_as_a_reader_sees_them(text: str, expected: str) -> None:
    terms = [
        CompanyTerm(value=value, kind=ValueKind.COMPANY)
        for value in ("Acme Corp", "\u534e\u4e3a", "Finch Labs")
    ]
    masked = engine.mask(text, terms)
    assert masked.text == expected
    assert engine.restore(masked.text, masked, masked.text).text == text
    assert bool(engine.find_leaks(text, masked, terms)) == (text != expected)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("USD 5,000,000 USD 6,000,000", "[AMOUNT_1] [AMOUNT_2]"),
        ("EUR 1,200,000\tUSD 1,500,000", "[AMOUNT_1]\t[AMOUNT_2]"),
        ("INR 5,00,000 INR 6,00,000 INR 7,00,000", "[AMOUNT_1] [AMOUNT_2] [AMOUNT_3]"),
        ("Rs. 500 Rs. 600", "[AMOUNT_1] [AMOUNT_2]"),
        ("USD\n5,000,000\nUSD\n6,000,000", "[AMOUNT_1]\n[AMOUNT_2]"),
        ("500 EUR 600 EUR", "[AMOUNT_1] [AMOUNT_2]"),
        ("500 USD 600", "[AMOUNT_1] [AMOUNT_2]"),
        ("| USD | 2,000,000 |", "| [AMOUNT_1] |"),
        ("| 2,000,000 | USD | 3,000,000 | USD |", "| [AMOUNT_1] | [AMOUNT_2] |"),
        ("| 3 | USD 5 | USD 6 |", "| 3 | [AMOUNT_1] | [AMOUNT_2] |"),
        ("$(2,000,000)", "[AMOUNT_1]"),
        ("P&L\tUSD 5,000,000\tUSD (6,000,000)", "P&L\t[AMOUNT_1]\t[AMOUNT_2]"),
        ("EUR 5,200,000 EUR (1,300,000) EUR 900,000", "[AMOUNT_1] [AMOUNT_2] [AMOUNT_3]"),
        ("USD (5,000,000) USD (6,000,000)", "[AMOUNT_1] [AMOUNT_2]"),
        ("USD 5,000,000 USD : 6,000,000", "[AMOUNT_1] [AMOUNT_2]"),
        ("USD 5,000,000 USD\n6,000,000", "[AMOUNT_1] [AMOUNT_2]"),
        ("USD\n5,000,000\nUSD\n(6,000,000)", "[AMOUNT_1]\n[AMOUNT_2]"),
        ("5,000,000 USD\n6,000,000 USD", "[AMOUNT_1]\n[AMOUNT_2]"),
        ("(2,000,000) USD", "[AMOUNT_1]"),
        ("between $5,000,000 and 6,000,000", "between [AMOUNT_1]"),
        ("5 - $6", "[AMOUNT_1]"),
        (
            "a fee.12.50\u00a3 x5USD iPhone15 USD 999",
            "a fee[AMOUNT_1] x[AMOUNT_2] iPhone15 [AMOUNT_3]",
        ),
        ("iPhone15 USD 999", "iPhone15 [AMOUNT_1]"),
        ("40k$, 5M$, 3 M$ and 10-20k$", "[AMOUNT_1], [AMOUNT_2], [AMOUNT_3] and [AMOUNT_4]"),
        ("Q1 - 5,000,000 USD", "Q1 - [AMOUNT_1]"),
        ("USD5 000 000", "[AMOUNT_1]"),
        ("500 and 750,000\n\u00a3", "[AMOUNT_1]"),
        ("Q1 - $5,000,000", "Q1 - [AMOUNT_1]"),
        ("Q1 500,000 USD", "Q1 [AMOUNT_1]"),
        ("Q1 to 5,000,000 USD", "Q1 to [AMOUNT_1]"),
        ("| 1 | USD | 5,000,000 |", "| [AMOUNT_1] | [AMOUNT_2] |"),
        ("| 1 | USD | 500 |", "| [AMOUNT_1] | [AMOUNT_2] |"),
        ("| 2024 | USD | (5,000,000) |", "| [AMOUNT_1] | ([AMOUNT_2]) |"),
        ("Revenue 2024 (USD): 5,000", "Revenue [AMOUNT_1]: [AMOUNT_2]"),
        ("| Revenue 2024 USD | 500 |", "| Revenue [AMOUNT_1] | [AMOUNT_2] |"),
        ("2024\nUSD\n5,000,000", "[AMOUNT_1]\n[AMOUNT_2]"),
        ("| 5,000 USD | 3 |", "| [AMOUNT_1] | 3 |"),
        ("-$5,000,000 -$6,000,000", "[AMOUNT_1] [AMOUNT_2]"),
        ("Price (USD): 5,000 or 6,000 (EUR)", "Price [AMOUNT_1] or [AMOUNT_2]"),
        ("clause 5 (USD 600)", "clause 5 ([AMOUNT_1])"),
        ("Rs.5000, USD -(5,000), _EUR_5000_", "[AMOUNT_1], [AMOUNT_2], _[AMOUNT_3]_"),
        ("$5,000 USD, USD5, 5USD", "[AMOUNT_1], [AMOUNT_2], [AMOUNT_3]"),
        ("$2,000,000 to 3,000,000", "[AMOUNT_1]"),
        ("2 million US dollars", "[AMOUNT_1]"),
        ("COP 5,000,000, then 5,000,000 COP", "[AMOUNT_1], then [AMOUNT_2]"),
    ],
)
def test_amounts_side_by_side_and_in_tables_are_all_hidden(text: str, expected: str) -> None:
    masked = engine.mask(text, ())
    assert masked.text == expected
    assert engine.find_leaks(masked.text, masked, ()) == []
    assert engine.restore(masked.text, masked, masked.text).text == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Acme **Corp**", "[COMPANY_1]**"),
        ("**Acme** Corp", "**[COMPANY_1]"),
        ("Ac**me** Corp", "[COMPANY_1]"),
        ("Acme_Corp", "[COMPANY_1]"),
        ("Acme**_Corp_**", "[COMPANY_1]_**"),
        ("> Acme\n> Corp", "> [COMPANY_1]"),
        ("Acme\ufe0f Corp", "[COMPANY_1]"),
        ("Ac\u034fme\u3164Corp", "[COMPANY_1]"),
        ("Acme \u03f9orp", "[COMPANY_1]"),
        ("\u1d00cme Corp", "[COMPANY_1]"),
        ("\u24b6cme Corp", "[COMPANY_1]"),
        ("john@**zeta**.example", "[EMAIL_1]"),
        ("john@zeta.example.2 more", "[EMAIL_1].2 more"),
        ("+1 **555** 010 1234", "[PHONE_1]"),
        ("**2,000,000** USD", "**[AMOUNT_1]"),
        ("2,000,000 **USD**", "[AMOUNT_1]**"),
        ("*2 million* euros", "*[AMOUNT_1]"),
        ("$2**M**", "[AMOUNT_1]**"),
        ("Acme\\_Corp", "[COMPANY_1]"),
        ("john\\_smith@zeta.example", "[EMAIL_1]"),
        ("Studio_54", "[COMPANY_1]"),
        ("**[COMPANY_1]** Acme **Corp**", "**[COMPANY_1]** [COMPANY_2]**"),
    ],
)
def test_formatting_inside_a_value_does_not_hide_it(text: str, expected: str) -> None:
    terms = [
        CompanyTerm(value=value, kind=ValueKind.COMPANY) for value in ("Acme Corp", "Studio 54")
    ]
    masked = engine.mask(text, terms)
    assert masked.text == expected
    assert engine.find_leaks(text, engine.mask("", ()), terms)
    assert engine.find_leaks(masked.text, masked, terms) == []
    assert engine.restore(masked.text, masked, masked.text).text == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("password (prod) -> hunter2", "password (prod) -> [SECRET_1]"),
        ("PIN (door) --> 4821", "PIN (door) --> [SECRET_1]"),
        ("password->hunter2!", "password->[SECRET_1]"),
        ("pin ->4821", "pin ->[SECRET_1]"),
        ("password ->\nhunter2", "password ->\n[SECRET_1]"),
        ("passphrase --> correct-horse battery staple", "passphrase --> [SECRET_1]"),
        ("api key -> sk1234", "api key -> [SECRET_1]"),
        ("API key ->a1b2c3d4e5", "API key ->[SECRET_1]"),
        ("api_key ->hunter2", "api_key ->[SECRET_1]"),
        ("$this->api_key->get2(); api_key->x2", None),
        ("def password(self) -> str:", None),
        ("def verify(self) -> AccessToken | None:\n    if x is None:", None),
        ("token->next2(); this->key->data[0]", None),
    ],
)
def test_an_arrow_can_lead_to_a_secret_but_not_in_code(text: str, expected: str | None) -> None:
    assert engine.mask(text, ()).text == (expected or text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("| Desk | 50 USD | 3 |\nStep 3", "| Desk | [AMOUNT_1] | 3 |\nStep 3"),
        ("Lunch 50 USD\n2025-01-02 Taxi", "Lunch [AMOUNT_1]\n2025-01-02 Taxi"),
        ("500 USD\n10115 Berlin", "[AMOUNT_1]\n10115 Berlin"),
        ("500 USD\n6,000", "[AMOUNT_1]\n[AMOUNT_2]"),
        ("5,000 USD: 3 people", "[AMOUNT_1]: 3 people"),
        ("| 1 | USD | 500 |", "| [AMOUNT_1] | [AMOUNT_2] |"),
        ("Revenue 2024 USD: 500", "Revenue [AMOUNT_1]: [AMOUNT_2]"),
        ("Revenue 2024 USD\n5,000", "Revenue [AMOUNT_1]\n[AMOUNT_2]"),
        ("Revenue 2024 (USD): 500", "Revenue [AMOUNT_1]: [AMOUNT_2]"),
        ("| 50 USD | 5,000 |", "| [AMOUNT_1] | [AMOUNT_2] |"),
    ],
)
def test_a_number_after_a_priced_one_is_hidden_only_if_it_may_be_the_price(
    text: str, expected: str
) -> None:
    assert engine.mask(text, ()).text == expected


def test_every_long_secret_is_reported_and_hidden_in_any_order() -> None:
    long = "x9" * 550
    masked = engine.mask(f"password: winter-moon\npassword: {long}", ())
    leaks = engine.find_leaks(f"winter-moon and {long}", masked, ())
    assert [(leak.start, leak.end) for leak in leaks] == [(0, 11), (16, 16 + len(long))]

    tokens = [f"{number}Zq" + "k" * 1100 for number in range(4)]
    text = "\n".join(f"password: {token}" for token in tokens) + "\nStill here. "
    masked = engine.mask(text + " ".join(reversed(tokens)), ())
    assert masked.text.endswith("Still here. [SECRET_4] [SECRET_3] [SECRET_2] [SECRET_1]")


@pytest.mark.parametrize(
    "repeated",
    [
        "1,",
        ".1",
        "12,345.67,",
        "api key \u201c",
        "api key \u00ab",
        "a**b",
        "\n> ",
        "key | \u201c",
        "pin:>\ra\r",
        "key:|\u2028",
        "password->\n",
    ],
)
def test_repeated_text_takes_no_long_time(repeated: str) -> None:
    text = repeated * (200_000 // len(repeated))
    start = perf_counter()
    engine.mask(text, TERMS)
    assert perf_counter() - start < 5


@pytest.mark.parametrize("start", ["100", "USD\n100", "PHP 100"])
@pytest.mark.parametrize("end", [",1234 USD", "5"])
def test_a_long_run_of_groups_takes_no_long_time(start: str, end: str) -> None:
    started = perf_counter()
    engine.mask(start + ",234" * 50_000 + end, ())
    assert perf_counter() - started < 5


def test_long_runs_after_a_label_or_currency_take_no_long_time() -> None:
    start = perf_counter()
    engine.mask("token is " + "." * 200_000 + "x", ())
    engine.mask("USD" + " " * 200_000 + "1 " * 100_000, ())
    assert perf_counter() - start < 5


def test_each_address_in_a_pair_is_hidden() -> None:
    masked = engine.mask("jane@zeta.example/john@zeta.example", ())
    assert masked.text == "[EMAIL_1]/[EMAIL_2]"


def test_a_very_short_secret_does_not_blank_out_the_rest() -> None:
    masked = engine.mask("key: a and data", ())
    assert masked.text == "key: [SECRET_1] and data"
    assert engine.find_leaks("data", masked, ()) == []
    assert len(engine.find_leaks("a", masked, ())) == 1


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
        ("password is ", "blue4moon", ""),
        ("password - ", "blue@moon", ""),
        ("password (portal): ", "winter-moon", ""),
        ("passcode: ", "code-forest", ""),
        ("PIN: ", "4821", ""),
        ("api key ", "abcd" + "1234" + "efgh", ""),
        ("api key password: ", "winter-moon", ""),
        ("pa\u200bss\u00adword\u200d (\ufeffportal): ", "winter\u2060moon", ""),
        ("passphrase: ", "all the made-up words", "\nNext line stays visible"),
        ("passphrase:\n", "all the made-up words", "\nNext line stays visible"),
        ("DB_PASSWORD=", "winter-moon", ""),
        ("AWS_SECRET_ACCESS_KEY=", "abcd/efgh", ""),
        ("userPassword: ", "winter-moon", ""),
        ("passwords: ", "winter-moon", ""),
        ("**Password**: ", "winter-moon", ""),
        ("**Password:** **", "winter-moon", "**, and"),
        ("_Password:_ ", "winter-moon", ""),
        ("| Password | ", "winter-moon", " |"),
        ("Password\uff1a", "winter-moon", ""),
        ("p\u0430ssword: ", "winter-moon", ""),
        ("| Password: | ", "winter-moon", " |"),
        ("| **Password:** | ", "winter-moon", " |"),
        ("| PIN: | ", "4821", " |"),
        ("> Password:\n> ", "winter-moon", ""),
        ("password:\n- ", "winter-moon", ""),
        ("password:\n  1. ", "winter-moon", ""),
        ("password:\n```text\n", "winter-moon", "\n```"),
        ("password: ```", "winter-moon", "```"),
        ("PIN: ", "12.", " Next"),
        ("PIN -> ", "4821", ""),
        ("password:\n\u2022 ", "winter-moon", ""),
        ("password: |2-\n  ", "winter-moon", ""),
        ('password: """\n', "winter-moon", '\n"""'),
        ("The password is: ", "winter-moon", ""),
        ("passphrase:\n> ", "all the made-up words", "\nNext"),
        ("db:\n  password: |\n    ", "winter-moon", "\n  user: x"),
        ("password: ", "winter\u2800moon", ""),
        ("password := ", "winter-moon", ""),
        ("'password' => '", "winter-moon", "'"),
        ('config["password"] = "', "winter moon", '"'),
        ("password is ", "tiger*", ""),
        ("api key and password: ", "winter-moon", ""),
        ("password: ", "[SECRET_8],winter-moon", ""),
        ("api\u2011key = “", "east meadow", "”"),
        ("password: \u2018", "Jules'river", "\u2019"),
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


@pytest.mark.parametrize(
    "text",
    [
        "the password is required",
        "the password is required.",
        "password - see section 4",
        "a key is needed",
        "api key management",
        "the **password is required** here",
        "Version 1.2.3 of 2024, page 12-14",
        "2024-01-15 12:30",
        "all 5 items, try 3 times, top 10",
        "PHP 8.2 upgrade, CVE-2024-12345, COP26, SDG 13",
        "in 2019 AMD launched the AMD 7800 CPU",
        "Revenue by year: 2019 2020 2021 2022",
        "| Key | T-shirt |",
        "max_tokens=500",
        "primary_key=True, foreign_key=None",
        "secrets: inherit",
        "snake_case_1234567",
        "def get_token(self) -> str:",
        "for key -> value in m: token->next; pass -> fail",
        "Pay in USD\n1.2 Scope of work",
        "| Password: |\n| next row |",
        "2*3*4*5*6*7*8*9 and 12 * 345 * 678",
        'passphrase: "[SECRET_1]"',
    ],
)
def test_secret_rules_leave_prose_and_placeholders_alone(text: str) -> None:
    assert engine.mask(text, ()).text == text
    assert engine.find_leaks(text, engine.mask("", ()), ()) == []


def test_a_hidden_secret_matches_with_look_alike_letters() -> None:
    masked = engine.mask("password: winter-moon", ())
    assert len(engine.find_leaks("w\u0456nter-moon", masked, ())) == 1


def test_hidden_secret_matches_with_inserted_invisible_characters() -> None:
    masked = engine.mask("password: bluebird", ())
    text = "before blue\u00adbirdafter"
    assert engine.find_leaks(text, masked, ()) == [
        Leak(7, 16, Reason.HIDDEN_BEFORE, ValueKind.SECRET)
    ]


@pytest.mark.parametrize("text", ["$5$5", "€1$5", "1$5€"])
def test_touching_amounts_mask_cleanly_and_restore(text: str) -> None:
    masked = engine.mask(text, ())
    assert PLACEHOLDER_PATTERN.sub("", masked.text) == ""
    assert engine.find_leaks(masked.text, masked, ()) == []
    assert engine.restore(masked.text, masked, masked.text).text == text


def test_approval_check_stays_clean_for_seeded_adjacent_fragments() -> None:
    terms = (CompanyTerm(value="Acme Corp", kind=ValueKind.COMPANY),)
    fragments = ("$5", "€1", "10£", "1$5€", "555-0106", "user@test.example", "Acme Corp", "; ", "x")
    seed = b"blackglass-adjacency-v1"
    for case in range(500):
        draws = sha256(seed + case.to_bytes(2)).digest()
        text = "".join(fragments[draw % len(fragments)] for draw in draws[1 : 3 + draws[0] % 10])
        masked = engine.mask(text, terms)
        assert engine.find_leaks(masked.text, masked, terms) == [], text
        restored = engine.restore(masked.text, masked, masked.text)
        assert restored.text == text
        assert restored.warnings == []


def test_secondary_masking_keeps_original_secret_detectable() -> None:
    terms = (CompanyTerm(value="[SECRET_1] Meadow", kind=ValueKind.COMPANY),)
    masked = engine.mask("password: bluebird Meadow", terms)
    assert masked.text == "password: [SECRET_1][COMPANY_1]"
    assert engine.find_leaks(masked.text, masked, terms) == []
    assert engine.find_leaks("bluebird", masked, terms) == [
        Leak(0, 8, Reason.HIDDEN_BEFORE, ValueKind.SECRET)
    ]


def test_bounded_rechecks_cover_plaintext_without_consuming_literal_placeholders() -> None:
    terms = tuple(
        CompanyTerm(value=value, kind=ValueKind.COMPANY)
        for value in ("Alpha", *(f"[COMPANY_{n}] B{n}" for n in range(1, 8)))
    )
    text = "Alpha B1 B2 B3 B4 B5 B6 B7 [PERSON_1] visible"
    masked = engine.mask(text, terms)
    assert "visible" not in masked.text
    assert "[PERSON_1]" in masked.text
    assert engine.find_leaks(masked.text, masked, terms) == []
    assert engine.restore(masked.text, masked, masked.text).text == text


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


def test_a_full_width_placeholder_gets_a_warning() -> None:
    masked = engine.mask("Acme Corp", TERMS)
    answer = "\uff3bCOMPANY_1\uff3d"
    restored = engine.restore(answer, masked, masked.text)
    assert restored.text == answer
    assert restored.warnings == [Finding(0, len(answer), Reason.CHANGED_PLACEHOLDER)]


def test_a_short_answer_cannot_grow_without_limit() -> None:
    masked = engine.mask("$" + "1" * 50_000, ())
    restored = engine.restore("[AMOUNT_1]" * 20_000, masked, masked.text)
    assert len(restored.text) < 11_000_000
    assert restored.text.endswith("[AMOUNT_1]")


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
    chunk = "password (portal) is required; api key management; " + "9" * 40 + "@bad." + "-123" * 10
    chunk += "    "
    prefix = (
        "A\u00adcme Corp\n" + chunk * (500_000 // len(chunk)) + "\n1 " + "234 " * 100_000 + "\n"
    )
    partial_key = (security_marker + "\n") * 1500
    text = prefix + partial_key + "Z" * (1_000_000 - len(prefix.encode()) - len(partial_key))
    terms = (
        CompanyTerm(value="Z" * 2000, kind=ValueKind.COMPANY),
        CompanyTerm(value="Acme Corp", kind=ValueKind.COMPANY),
    )
    started = perf_counter()
    masked = engine.mask(text, terms)
    assert masked.text.startswith("[COMPANY_1]\n")
    assert masked.text.endswith("[SECRET_1]")
    assert masked.hidden["[SECRET_1]"].original == text[len(prefix) :]
    assert engine.find_leaks(masked.text, masked, terms) == []
    assert perf_counter() - started < 5


def _nested_secrets() -> str:
    values = "".join(f"key:{'a' * length}\n" for length in range(1, 900))
    return values + "a" * 600_000


@pytest.mark.parametrize(
    "text",
    [
        _nested_secrets(),
        "eyJ-" * 250_000,
        "eyJa." * 200_000,
        "(12)" * 250_000,
        "12-" * 330_000,
        "1 to " * 200_000,
        "password**" * 100_000,
        "a@b." * 250_000,
        "_" * 1_000_000,
    ],
    ids=["nested", "jwt", "jwt parts", "brackets", "phone", "range", "label", "email", "marks"],
)
def test_crafted_documents_do_not_stall_the_vault(text: str) -> None:
    started = perf_counter()
    masked = engine.mask(text, TERMS)
    assert engine.find_leaks(masked.text, masked, TERMS) == []
    assert perf_counter() - started < 8
