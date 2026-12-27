import time

import pytest

from contracts import ValueKind
from vault.engine import MaskingEngine
from vault.interfaces import Reason

ENGINE = MaskingEngine()


def masked(text: str) -> str:
    return ENGINE.mask(text, ()).text


@pytest.mark.parametrize(
    "date",
    [
        *("12/09/1958", "12-09-1958", "12.09.1958", "1958-09-12", "1958/09/12", "12/9/58"),
        *("12 09 1958", "12 / 09 / 1958", "12\u201309\u20131958"),
        *("12 September 1958", "12th September, 1958", "12th of Sept. 1958", "12-Sep-1958"),
        *("September 12, 1958", "Sep 12 1958", "SEPTEMBER 12TH, 1958", "12 Sep 58", "12 Sep '58"),
        *("September 1958", "12 September", "1958", "the 12th day of September 1958"),
    ],
)
@pytest.mark.parametrize(
    "sentence",
    [
        "Mrs A, born {}, is well.",
        "DOB: {}\nRamipril",
        "D.O.B. {}",
        "Date of birth: {}.",
        "born on {}",
    ],
)
def test_a_date_of_birth_is_hidden_in_every_form(sentence: str, date: str) -> None:
    the = "the " if date.startswith("the ") else ""
    assert masked(sentence.format(date)) == sentence.format(f"{the}[BIRTHDATE_1]")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Date of birth (dd/mm/yyyy): 12/09/1958", "Date of birth (dd/mm/yyyy): [BIRTHDATE_1]"),
        ("**DOB:** 12/09/1958", "**DOB:** [BIRTHDATE_1]"),
        ("date_of_birth=1958-09-12", "date_of_birth=[BIRTHDATE_1]"),
        ("Date of birth\n12/09/1958", "Date of birth\n[BIRTHDATE_1]"),
        ("She was born in Leeds on 3 May 1980.", "She was born in Leeds on [BIRTHDATE_1]."),
        ("born at 14 High Street on 3 May 1980", "born at 14 High Street on [BIRTHDATE_1]"),
        ("Born in St. Ives on 3 May 1980.", "Born in St. Ives on [BIRTHDATE_1]."),
        ("Her birthday is 3 May.", "Her birthday is [BIRTHDATE_1]."),
        ("3 May 1980 (DOB)", "[BIRTHDATE_1] (DOB)"),
        ("3 May 1980 is his date of birth", "[BIRTHDATE_1] is his date of birth"),
        (
            "The twins' dates of birth: 1/2/2015 and 3/4/2017.",
            "The twins' dates of birth: [BIRTHDATE_1] and [BIRTHDATE_2].",
        ),
        ("Born 12/09/1958. See 12/09/1958.", "Born [BIRTHDATE_1]. See [BIRTHDATE_1]."),
    ],
)
def test_labels_are_found_where_people_write_them(text: str, expected: str) -> None:
    assert masked(text) == expected


@pytest.mark.parametrize("separator", ["\t", "|", " | ", ";", ","])
def test_a_table_column_of_birth_dates_is_hidden(separator: str) -> None:
    rows = [
        ("Name", "DOB", "Joined"),
        ("a", "12/09/1958", "01/02/2020"),
        ("b", "3 May 1980", "05/06/2021"),
        ("c", "", "07/08/2022"),
    ]
    lines = [separator.join(row) for row in rows]

    text = masked("\n".join([*lines, "Next review 01/02/2027"]))

    expected = [("Name", "DOB", "Joined"), ("a", "[BIRTHDATE_1]", "01/02/2020")]
    expected += [("b", "[BIRTHDATE_2]", "05/06/2021"), ("c", "", "07/08/2022")]
    assert text == "\n".join([*map(separator.join, expected), "Next review 01/02/2027"])


@pytest.mark.parametrize(
    "text",
    [
        "This agreement starts on 4 January 2026.",
        "The X-ray on 03/02/2026 was clear.",
        "Stubborn stains. Cleaned 03/02/2026.",
        "He was born in Leeds. He joined on 3 May 2020.",
        "Date of birth: not given\n\nSeen on 03/02/2026",
        "Version 1.2.2024 and invoice 2026/0417",
        "newborn care, 2026 edition",
    ],
)
def test_other_dates_stay_readable(text: str) -> None:
    assert masked(text) == text


def test_a_date_of_birth_cannot_be_typed_back_and_is_restored() -> None:
    text = "Mrs A, born 12/09/1958."
    document = ENGINE.mask(text, ())

    assert document.hidden["[BIRTHDATE_1]"].reason == Reason.BIRTHDATE
    [leak] = ENGINE.find_leaks("Is 12/09/1958 right?", document, ())
    assert leak.kind == ValueKind.BIRTHDATE
    assert ENGINE.find_leaks(document.text, document, ()) == []
    assert ENGINE.restore(document.text, document, document.text).text == text


@pytest.mark.parametrize(
    "part",
    ["born ", "DOB\t", "born 1 ", "1/", "DOB|1/1/2000\n", "3 May ", "\t\n", "birth", "1 " * 5],
)
def test_hostile_text_takes_no_longer_than_its_length(part: str) -> None:
    started = time.monotonic()
    masked(part * (200_000 // len(part)))
    assert time.monotonic() - started < 10
