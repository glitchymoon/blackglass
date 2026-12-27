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
        ("Date of birth:\n\n12/09/1958", "Date of birth:\n\n[BIRTHDATE_1]"),
        ("Date of birth (dd/mm/yyyy)\r\n12/09/1958", "Date of birth (dd/mm/yyyy)\r\n[BIRTHDATE_1]"),
        ('"dateOfBirth": "1958-09-12"', '"dateOfBirth": "[BIRTHDATE_1]"'),
        (
            "Date and place of birth: 12/09/1958, Leeds",
            "Date and place of birth: [BIRTHDATE_1], Leeds",
        ),
        ("D/O/B: 12/09/1958", "D/O/B: [BIRTHDATE_1]"),
        ("DOB [12/09/1958]", "DOB [[BIRTHDATE_1]]"),
        ("DOB:12SEP1958", "DOB:[BIRTHDATE_1]"),
        ("DOB 12SEP58", "DOB [BIRTHDATE_1]"),
        ("DOB: 09/1958", "DOB: [BIRTHDATE_1]"),
        ("Year of birth: 1958", "Year of birth: [BIRTHDATE_1]"),
        ("Ann Poe (b. 12 September 1958)", "Ann Poe (b. [BIRTHDATE_1])"),
        ("Date  of\u00a0birth: 12/09/1958", "Date  of\u00a0birth: [BIRTHDATE_1]"),
        ("Dates of birth:\n1/2/2015\n3/4/2017", "Dates of birth:\n[BIRTHDATE_1]\n[BIRTHDATE_2]"),
        ("DOBs: 1/2/2015, 3/4/2017", "DOBs: [BIRTHDATE_1], [BIRTHDATE_2]"),
        ("Date of birth for Mrs. Poe is 12/09/1958", "Date of birth for Mrs. Poe is [BIRTHDATE_1]"),
        ("She was born on\n3 May 1980.", "She was born on\n[BIRTHDATE_1]."),
        ("| Born | 3 May 1980 | Leeds |", "| Born | [BIRTHDATE_1] | Leeds |"),
        # The date that follows is an ordinary one.
        (
            "Jane  DOB: 12/09/1958  Admitted: 03/02/2026  Discharged: 09/02/2026",
            "Jane  DOB: [BIRTHDATE_1]  Admitted: 03/02/2026  Discharged: 09/02/2026",
        ),
        ("DOB: 12/09/1958, admitted 03/02/2026", "DOB: [BIRTHDATE_1], admitted 03/02/2026"),
        ("Date: 03/02/2026, DOB: 12/09/1958", "Date: 03/02/2026, DOB: [BIRTHDATE_1]"),
        (
            "Open at nine.\nDOB 12/09/1958 1/2/26 2/2/26 3/2/26 4/2/26\nAll well.",
            "Open at nine.\nDOB [BIRTHDATE_1] 1/2/26 2/2/26 3/2/26 4/2/26\nAll well.",
        ),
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


HIDDEN = "[BIRTHDATE_1]"


@pytest.mark.parametrize(
    ("table", "date"),
    [
        ("name,dob\nJane,{}\n", "1958-09-12"),
        ("Name\tSex\tDate of birth\nJane\tF\t{}", "12/09/1958"),
        ("Name\tSex\tDate of birth\r\nJane\tF\t{}\r\n", "12/09/1958"),
        ('name,dob,sex\n"Smith, Jane",{},F', "1958-09-12"),
        ('"name","dob"\n"Jane","{}"', "1958-09-12"),
        ("| Name | Patient DOB | Sex |\n|---|---|---|\n| Jane | {} | F |", "12/09/1958"),
        ("name,patient_dob,sex\nJane,{},F", "1958-09-12"),
        ("Name|DOB\nJane|{} (67)", "12/09/1958"),
        ("Name|DOB\nJane|{} 00:00:00", "1958-09-12"),
        ("Name|DOB\nJane|Thu {}", "12 Sep 1958"),
        ("Name        DOB         Sex\nJane Poe    {}  F", "12/09/1958"),
        ("Name,Born,Joined\nJane,{},01/02/2020", "1958"),
    ],
)
def test_tables_are_read_as_people_write_them(table: str, date: str) -> None:
    assert masked(table.format(date)) == table.format(HIDDEN)


def test_a_row_of_birth_dates_hides_nothing_else() -> None:
    text = "Field,Ann,Bob,Cat,Dan,Eve\nDOB,{},{},{},{},{}\nStart,1/1/2020,,,,\nAll five work here."
    dates = ("1/2/1981", "2/3/1982", "3/4/1983", "4/5/1984", "5/6/1985")
    hidden = [f"[BIRTHDATE_{number}]" for number in range(1, 6)]
    assert masked(text.format(*dates)) == text.format(*hidden)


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
        "Costs born by the client from 1 January 2026",
        "DOB: n/a, start date: 1 May 2024",
        "Employee must supply date of birth before 1 May 2024",
        "Mrs A, born in Leeds, left.\nOn Monday, 3 May 2026, she came back.",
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


def test_wide_and_empty_tables_take_no_longer_than_their_length() -> None:
    started = time.monotonic()
    masked("DOB|x\n" + " " * 300_000 + "|1\n")
    masked("DOB|" * 25_000 + "\n" + "a|" * 50_000 + "\n")
    masked('DOB,"' + 'a,"' * 60_000)
    assert time.monotonic() - started < 10
