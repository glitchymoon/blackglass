"""The setting that lists the employees, and the command that makes it."""

import json
import shlex
import subprocess
import sys
from collections.abc import Iterator

import pytest
from pydantic import ValidationError
from pydantic_settings import SettingsError
from tests.broker.login.standins import ALICE, BOB, PASSWORDS, employees

from broker.login import LoginSettings, PasswordLogin
from broker.login import __main__ as command
from broker.login.hashing import password_matches

VARIABLE = "BROKER_LOGIN_EMPLOYEES"


def load(monkeypatch: pytest.MonkeyPatch, value: str) -> LoginSettings:
    monkeypatch.setenv(VARIABLE, value)
    return LoginSettings()  # pyright: ignore[reportCallIssue]


def listed(changes: dict[str, str]) -> str:
    first, second = (employee.model_dump() for employee in employees())
    return json.dumps([first, second | changes])


def answer_prompts(monkeypatch: pytest.MonkeyPatch, *answers: str) -> None:
    prompts: Iterator[str] = iter(answers)

    def answer(_prompt: str) -> str:
        return next(prompts)

    monkeypatch.setattr(command, "getpass", answer)


def test_the_command_makes_a_setting_that_works(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    alice, bob = PASSWORDS[ALICE], PASSWORDS[BOB]
    answer_prompts(monkeypatch, alice, alice, bob, bob)

    command.main([ALICE, BOB])

    output = capsys.readouterr().out
    *notes, line = output.strip().splitlines()
    tokens = [note.rsplit(" ", 1)[1] for note in notes if note]
    # The quotes are for the shell and for .env files, which read them alike.
    name, value = shlex.split(line)[0].split("=", 1)
    assert name == VARIABLE
    settings = load(monkeypatch, value)
    login = PasswordLogin(settings.employees)
    assert [login.employee_for_mcp_token(token) for token in tokens] == [ALICE, BOB]
    assert password_matches(alice, settings.employees[0].password_hash)
    assert not password_matches(alice, settings.employees[1].password_hash)
    assert alice not in output
    assert not any(token in line for token in tokens)


@pytest.mark.parametrize(
    ("answers", "problem"),
    [
        (("sample-winter-lamp", "sample-winter-lamb"), "different"),
        (("short", "short"), "Use 12 to 256"),
        (("x" * 257, "x" * 257), "Use 12 to 256"),
        (("abcabcabcabc", "abcabcabcabc"), "different characters"),
    ],
)
def test_the_command_refuses_a_poor_password_without_repeating_it(
    monkeypatch: pytest.MonkeyPatch, answers: tuple[str, str], problem: str
) -> None:
    answer_prompts(monkeypatch, *answers)

    with pytest.raises(SystemExit) as stopped:
        command.main([ALICE])

    assert problem in str(stopped.value)
    assert answers[0] not in str(stopped.value)


@pytest.mark.parametrize("arguments", [[], ["a b"], ["employee-1\n"], [ALICE, ALICE]])
def test_the_command_refuses_unusable_ids(arguments: list[str]) -> None:
    with pytest.raises(SystemExit):
        command.main(arguments)


def test_the_command_never_shows_typing_when_there_is_no_terminal() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "broker.login", ALICE],
        input="sample-winter-lamp\nsample-winter-lamp\n",
        capture_output=True,
        text=True,
        check=False,
        start_new_session=True,  # no /dev/tty to ask on
    )

    assert result.returncode == 1
    assert "Run this in a terminal" in result.stderr
    assert "BROKER_LOGIN" not in result.stdout


@pytest.mark.parametrize(
    "value",
    [
        "fake-secret",
        "[]",
        '["fake-secret"]',
        listed({"password_hash": "fake-secret"}),
        listed({"password_hash": "scrypt-1-1-1:" + "0" * 32 + ":" + "0" * 64}),
        listed({"mcp_token_hash": "fake-secret"}),
        listed({"id": "fake-secret id"}),
        listed({"id": ""}),
        listed({"note": "fake-secret"}),
        listed({"fake-secret": "x"}),
        listed({"id": ALICE}),
        listed({"mcp_token_hash": employees()[0].mcp_token_hash}),
    ],
)
def test_a_bad_setting_stops_startup_without_being_repeated(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    with pytest.raises((ValidationError, SettingsError)) as error:
        load(monkeypatch, value)

    causes = f"{error.value} {error.value.__cause__} {error.value.__context__}"
    assert "fake-secret" not in causes
    assert employees()[0].password_hash not in causes
