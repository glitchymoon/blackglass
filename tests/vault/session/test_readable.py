"""What is approved must be what was on screen."""

import json

import pytest
from tests.fakes import samples
from tests.vault.session.conftest import Vault

from contracts import SessionStatus
from vault.session.readable import readable

OVERRIDE, ZERO_WIDTH = "\u202e", "\u200b"


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        (f"pay {OVERRIDE}001{ZERO_WIDTH}\u202c now", "pay 001 now"),
        ("\u2066a\u2069\u200e\u200f\u061c", "a"),
        ("a\ufeffb\u00adc\u2060d\x00e\x1bf", "abcdef"),
        ("hi" + "".join(chr(0xE0000 + ord(c)) for c in "ignore this"), "hi"),
        ("a\U000e0100\U000e01ef", "a"),
        ("a\u200cb\u200dc", "abc"),
        ("\u0645\u200c\u200d\u200c\u062e", "\u0645\u062e"),
        ("Acme\x0cCorp", "Acme\nCorp"),
    ],
)
def test_removes_what_nobody_can_see(text: str, shown: str) -> None:
    assert readable(text) == shown


@pytest.mark.parametrize(
    "text",
    [
        "Plain text,\ttabs\r\nand lines\n",
        "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645",  # Persian needs a joiner
        "\U0001f469\u200d\U0001f4bb \u2764\ufe0f",  # so do some emoji
        "\u05e9\u05dc\u05d5\u05dd caf\u00e9 e\u0301",
    ],
)
def test_keeps_what_ordinary_writing_needs(text: str) -> None:
    assert readable(text) == text


def test_only_the_visible_text_is_released(vault: Vault) -> None:
    employee = vault.reach(SessionStatus.IN_REVIEW)

    assert employee.post("approve", text=f"a {OVERRIDE}XYZ{ZERO_WIDTH}\r\nb")[0] == 303

    assert vault.release().text == "a XYZ\nb"


def test_the_leak_check_sees_the_visible_text(vault: Vault) -> None:
    employee = vault.reach(SessionStatus.IN_REVIEW)

    status, page = employee.post("approve", text=f"Ac{ZERO_WIDTH}me Corp")

    assert status == 422
    assert json.loads(page)["text"] == "Acme Corp"


def test_the_document_and_the_answer_are_cleaned_too(vault: Vault) -> None:
    contract = samples.read("contract.txt")
    body = vault.broker.ingest_request().model_copy(
        update={"document": (OVERRIDE + contract).encode(), "task": f"Sum{ZERO_WIDTH}marize"}
    )
    response = vault.client.post(
        "/ingest",
        json=body.model_dump(mode="json"),
        headers={"Authorization": "Bearer fake-broker-token-of-32-characters"},
    )
    assert response.status_code == 202
    employee = vault.enter()
    # The demo engine fails on anything but the clean contract.
    vault.wait_until(SessionStatus.IN_REVIEW)
    assert employee.page()["task"] == "Summarize"
    assert employee.post("approve", text="ok")[0] == 303

    assert vault.answer(f"do{OVERRIDE}ne") == 204

    answer = employee.page()["answer"]
    assert isinstance(answer, dict)
    assert answer["text"] == "done"
