import random
from collections.abc import Iterator
from pathlib import Path

import pytest

import vault.names
from contracts import CompanyTerm, ValueKind
from vault.engine import MaskingEngine
from vault.interfaces import Reason
from vault.names import LocalNameFinder, NameSettings
from vault.names.model import Found
from vault.names.rules import names

PERSON, COMPANY = ValueKind.PERSON, ValueKind.COMPANY


def found_in(text: str) -> set[str]:
    return {name.value for name in LocalNameFinder(NameSettings()).find_names(text).names}


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("Then Ms Raman left.", {"Raman"}),
        ("Mr. Kofi Mensah agreed.", {"Kofi Mensah", "Kofi", "Mensah"}),
        ("Mr and Mrs Ito came.", {"Ito"}),
        ("Dr van der Merwe called.", {"van der Merwe", "Merwe"}),
        ("Dear Ada. Thanks for that.", {"Ada"}),
        ("Name: Lakshmi Iyer\nTitle: Director", {"Lakshmi Iyer", "Lakshmi", "Iyer"}),
        ("we met J. K. Okafor there", {"J. K. Okafor", "Okafor"}),
        ("[09:14] weiling: hello", {"weiling"}),
        ("from Kaveri Analytics Private Limited today",
         {"Kaveri Analytics Private Limited", "Kaveri Analytics Private",
              "Kaveri Analytics", "Kaveri"}),
        ("Marlowe & Finch Jewellers", {"Marlowe & Finch Jewellers", "Marlowe & Finch"}),
        ("Mara Quill of Fable Works owes it.", {"Fable Works", "Fable"}),
        ("Acme Corp and Northwind Ltd", {"Acme Corp", "Acme", "Northwind Ltd", "Northwind"}),
        ("1. Fees. Acme Corp pays.", {"Acme Corp", "Acme"}),
        ("The Lantern Group", {"Lantern Group", "Lantern"}),
        ("Finance Lantern Ltd", {"Lantern Ltd", "Lantern"}),
        ("Hale and Sons Ltd", {"Sons Ltd"}),
        ("Mr A. Poe", {"A. Poe", "Poe"}),
        ("Mr Omar bin", {"Omar"}),
        ("It was signed by Dr", set[str]()),
        ("Mr Xi", {"Xi"}),
        ("Ms Raman's contract", {"Raman"}),
        ("Dear Mr Case.", {"Case"}),
        ("MS RAMAN'S CONTRACT", {"RAMAN"}),
        ("Ms Raman\u02bcs contract", {"Raman"}),
        ("Mr Judge agreed.", {"Judge"}),
        ("Prof Case agreed.", {"Case"}),
        ("Mr Ivo Raman Tenant", {"Ivo Raman Tenant", "Ivo", "Raman"}),
        ("we use MS Office and MS Teams", set[str]()),
        ("due to McDonald's Ltd today", {"McDonald's Ltd", "McDonald's"}),
        ("PAYEE: Nature's Kitchen", {"Nature's Kitchen", "Nature's"}),
        ("The Doctor's Note is attached.", set[str]()),
        ("by Alphabet's Waymo LLC", {"Alphabet's Waymo LLC", "Alphabet's Waymo", "Waymo LLC",
              "Waymo"}),
        ("Acme Ltd's offer", {"Acme Ltd", "Acme"}),
        ("Ask Dr Manager", {"Manager"}),
        ("Mrs Cloe\u0301 Dube\u0301", {"Clo\u00e9 Dub\u00e9", "Clo\u00e9", "Dub\u00e9"}),
        ("Mr M\u0304ari X\u0301u", {"M\u0304ari X\u0301u", "M\u0304ari", "X\u0301u"}),
        ("3 Partners", set[str]()),
        ("Ms A Bee Cee Dee Eff Gee Haitch", {"A Bee Cee Dee Eff Gee", "Bee", "Cee", "Dee", "Eff",
              "Gee"}),
    ],
)  # fmt: skip
def test_obvious_names_need_no_model(text: str, names: set[str]) -> None:
    assert found_in(text) == names


@pytest.mark.parametrize(
    "text",
    [
        "Dear Customer,",
        "Dear Sir or Madam,",
        "The Supplier shall pay the Customer.",
        "Signed: the Buyer",
        "A. Services\nB. Fees",
        "The Group",
        "To: All Employees",
        "",
    ],
)
def test_roles_and_headings_are_not_names(text: str) -> None:
    assert found_in(text) == set()


class StandInModel:
    """Finds the names it is told to, one chunk each."""

    names: tuple[tuple[str, ValueKind], ...] = ()
    error: Exception | None = None

    def __init__(self, folder: Path, threads: int) -> None: ...

    def find(self, text: str) -> Iterator[list[Found]]:
        for name, kind in self.names:
            start = text.index(name)
            yield [Found(start, start + len(name), kind)]
        if self.error:
            raise self.error


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> type[StandInModel]:
    class Model(StandInModel): ...

    monkeypatch.setattr(vault.names, "NameModel", Model)
    return Model


def finder(time_limit: float = 60) -> LocalNameFinder:
    return LocalNameFinder(NameSettings(model_folder=Path("unused"), time_limit=time_limit))


def test_the_model_adds_to_the_rules(model: type[StandInModel]) -> None:
    model.names = (("Priya Raman", PERSON),)

    report = finder().find_names("Priya Raman met Ms Osei.")

    assert report.used_model
    assert {name.value for name in report.names} == {"Priya Raman", "Priya", "Raman", "Osei"}


def test_without_a_model_the_report_says_so() -> None:
    assert not LocalNameFinder(NameSettings()).find_names("Ms Osei").used_model


def test_a_broken_model_keeps_what_was_found_and_logs_no_text(
    model: type[StandInModel], caplog: pytest.LogCaptureFixture
) -> None:
    model.names = (("Priya Raman", PERSON),)
    model.error = RuntimeError("could not read Priya Raman")

    report = finder().find_names("Priya Raman met Ms Osei.")

    assert not report.used_model
    assert {name.value for name in report.names} == {"Priya Raman", "Priya", "Raman", "Osei"}
    assert "RuntimeError" in caplog.text
    assert "Priya" not in caplog.text
    assert "Priya" not in repr(report)


def test_a_missing_model_folder_is_not_an_error(tmp_path: Path) -> None:
    settings = NameSettings(model_folder=tmp_path / "missing")
    report = LocalNameFinder(settings).find_names("Ms Osei")
    assert not report.used_model
    assert [name.value for name in report.names] == ["Osei"]


def test_the_time_limit_stops_between_two_chunks(model: type[StandInModel]) -> None:
    model.names = (("Ada", PERSON), ("Bo", PERSON))
    report = finder(time_limit=1e-9).find_names("Ada and Bo")
    assert not report.used_model
    assert [name.value for name in report.names] == ["Ada"]


def test_the_settings_do_not_print_a_bad_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VAULT_NAMES_THREADS", "fake-secret")
    with pytest.raises(ValueError, match="threads") as error:
        NameSettings()
    assert "fake-secret" not in str(error.value)


def found(*names: str) -> list[CompanyTerm]:
    return [CompanyTerm(value=name, kind=PERSON) for name in names]


def test_an_everyday_word_is_hidden_only_as_a_name() -> None:
    engine = MaskingEngine()
    text = "Will Grant will hope to grant it. WILL GRANT signed."

    masked = engine.mask(text, (), found("Will Grant", "Will", "Grant"))

    assert masked.text == "[PERSON_1] will hope to grant it. [PERSON_1] signed."
    assert engine.find_leaks(masked.text, masked, ()) == []
    assert engine.find_leaks("Ask Will", engine.mask("Will", (), found("Will")), ())


def test_the_leak_check_lets_an_everyday_word_through_but_not_the_name() -> None:
    engine = MaskingEngine()
    masked = engine.mask("Will said he will.", (), found("Will"))

    assert masked.text == "[PERSON_1] said he will."
    assert engine.find_leaks("He will", masked, ()) == []
    assert engine.find_leaks("Ask Will", masked, ())
    assert engine.find_leaks("ask priya", engine.mask("Priya", (), found("Priya")), ())


def test_a_listed_name_is_hidden_in_any_case_even_if_it_was_also_found() -> None:
    terms = [CompanyTerm(value="Will", kind=PERSON)]
    masked = MaskingEngine().mask("Will said he will.", terms, found("Will"))
    assert masked.text == "[PERSON_1] said he [PERSON_1]."
    assert masked.hidden["[PERSON_1]"].reason == Reason.COMPANY_LIST


def test_a_name_written_in_lower_case_is_hidden_in_lower_case() -> None:
    assert MaskingEngine().mask("ask will", (), found("will")).text == "ask [PERSON_1]"
    assert MaskingEngine().mask("Priya. ask priya", (), found("Priya")).text == (
        "[PERSON_1]. ask [PERSON_1]"
    )


def test_a_short_form_the_document_never_used_cannot_be_typed_back() -> None:
    engine = MaskingEngine()
    masked = engine.mask(
        "Krzysztof Nowak left.", (), found("Krzysztof Nowak", "Krzysztof", "Nowak")
    )

    for typed in ("Ask Krzysztof", "ask krzysztof", "Mr Nowak"):
        [leak] = engine.find_leaks(typed, masked, ())
        assert leak.reason == Reason.FOUND
    assert "Nowak" not in repr(masked)


def test_an_accent_written_as_its_own_character_hides_the_name() -> None:
    text = "Mrs Rene\u0301e Dube\u0301 signed. Dube\u0301 pays."
    names = LocalNameFinder(NameSettings()).find_names(text).names
    assert MaskingEngine().mask(text, (), names).text == "Mrs [PERSON_1] signed. [PERSON_2] pays."


@pytest.mark.parametrize(
    ("company", "forms"),
    [
        ("360 Capital Ltd", {"360 Capital Ltd", "360 Capital", "360"}),
        ("2024 Holdings Ltd", {"2024 Holdings Ltd", "2024 Holdings"}),
        ("3 Partners LLP", {"3 Partners LLP", "3 Partners"}),
        ("365 Finance", {"365 Finance", "365"}),
        ("Board 2", set[str]()),
    ],
)
def test_a_number_alone_is_a_short_form_only_if_it_tells(company: str, forms: set[str]) -> None:
    assert {name.value for name in names(company, COMPANY)} == forms


def test_a_name_that_is_also_a_role_leaves_the_role_readable() -> None:
    text = "Dear Mr Case. Case agreed to close the case."
    names = LocalNameFinder(NameSettings()).find_names(text).names
    masked = MaskingEngine().mask(text, (), names)
    assert masked.text == "Dear Mr [PERSON_1]. [PERSON_1] agreed to close the case."


def test_the_reason_says_it_was_found() -> None:
    masked = MaskingEngine().mask("Ask Priya", (), found("Priya"))
    assert masked.hidden["[PERSON_1]"].reason == Reason.FOUND


def test_only_a_name_the_model_alone_found_is_credited_to_the_model() -> None:
    masked = MaskingEngine().mask("Ask Priya and Ms Osei", (), found("Priya", "Osei"), {"Priya"})
    assert masked.hidden["[PERSON_1]"].reason == Reason.FOUND_BY_MODEL
    assert masked.hidden["[PERSON_2]"].reason == Reason.FOUND


def test_names_the_rules_find_are_never_credited_to_the_model() -> None:
    report = LocalNameFinder(NameSettings()).find_names("Ms Osei signed.")
    assert {name.value for name in report.names} == {"Osei"}
    assert report.by_model == frozenset()
    masked = MaskingEngine().mask("Ms Osei signed.", (), report.names, report.by_model)
    assert masked.hidden["[PERSON_1]"].reason == Reason.FOUND


def test_a_name_the_model_found_is_still_treated_as_a_guess() -> None:
    engine = MaskingEngine()
    assert engine.mask("ask will", (), found("will"), {"will"}).text == "ask [PERSON_1]"
    masked = engine.mask("Ask Priya.", (), found("Priya"), {"Priya"})
    [leak] = engine.find_leaks("ask priya", masked, ())
    assert leak.reason == Reason.HIDDEN_BEFORE


_NAMES = ("Priya Raman", "Priya", "Raman", "O\u2019Dea", "Jos\u00e9", "Wi\u015bniewska", "Al-Amin")
_NOISE = (
    *("the", "will", "pays", "$1,200", "a@b.example", "\n", "\t", "**", "_", ".", ",", "(", ")"),
    *("\u00a0", "\u200b", "[PERSON_1]", "[COMPANY_9]", "\U0001f600", "e\u0301", "'s", "PRIYA"),
)


@pytest.mark.parametrize("seed", range(300))
def test_no_found_name_survives_and_everything_comes_back(seed: int) -> None:
    chance = random.Random(seed)  # noqa: S311 - test data
    joints = ("", " ", " ", " ")
    text = "".join(
        chance.choice(_NAMES if chance.random() < 0.4 else _NOISE) + chance.choice(joints)
        for _ in range(chance.randint(1, 40))
    )
    engine = MaskingEngine()

    masked = engine.mask(text, (), found(*_NAMES))

    assert engine.find_leaks(masked.text, masked, ()) == []
    # Two ways to write one name share a placeholder, which brings back the first of them.
    if len({value.original.casefold() for value in masked.hidden.values()}) == len(masked.hidden):
        restored = engine.restore(masked.text, masked, masked.text).text
        assert len(engine.mask(restored, (), found(*_NAMES)).hidden) == len(masked.hidden)
