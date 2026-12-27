"""The page script, run with the Node that Pyright already installs."""

import json
from pathlib import Path
from typing import Any

import pytest
from nodejs_wheel import node

from contracts import SessionStatus
from vault.pages import Pages, static_files

SCRIPT = Path(str(static_files.directory)) / "pages.js"
FAKE_BROWSER = Path(__file__).with_name("fake_browser.js")
CUT_OFF = Pages().waiting(SessionStatus.PREPARING, "token").partition("</h1>")[0]
COULD_NOT_RUN = "Could not run the test"


def run(**scenario: object) -> Any:
    result = node(
        [str(FAKE_BROWSER), str(SCRIPT)],
        return_completed_process=True,
        input=json.dumps(scenario),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def drill(reply: dict[str, object] | None) -> Any:
    return run(page="drill", replies=[reply])


def test_the_isolation_button_posts_the_csrf_token() -> None:
    outcome = drill({"status": 200, "body": '{"blocked": true}'})

    assert outcome["requests"] == [{"url": "/review/drill", "method": "POST", "body": "csrf=token"}]
    ready, stayed, running, done = outcome["seen"]
    assert ready == {"disabled": False, "message": ""}
    assert stayed == "stayed"
    assert running["disabled"]
    assert running["message"].startswith("Testing")
    assert not done["disabled"]


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (
            {"status": 200, "body": '{"blocked": true}'},
            "Blocked. Both attempts to reach the internet failed.",
        ),
        (
            {"status": 200, "body": '{"blocked": false}'},
            "Not blocked: this vault can reach the internet",
        ),
        (None, COULD_NOT_RUN),
        ({"status": 403, "body": '{"blocked": true}'}, COULD_NOT_RUN),
        ({"status": 500, "body": "oops"}, COULD_NOT_RUN),
        ({"status": 200, "body": "<!doctype html>"}, COULD_NOT_RUN),
        ({"status": 200, "body": "{}"}, COULD_NOT_RUN),
        ({"status": 200, "body": "null"}, COULD_NOT_RUN),
        ({"status": 200, "body": '{"blocked": "false"}'}, COULD_NOT_RUN),
        ({"status": 200, "body": '{"blocked": 1}'}, COULD_NOT_RUN),
    ],
)
def test_only_a_real_result_is_reported_as_one(
    reply: dict[str, object] | None, message: str
) -> None:
    assert drill(reply)["seen"][-1] == {"disabled": False, "message": message}


def test_no_page_text_claims_anything_about_dns() -> None:
    assert "DNS" not in SCRIPT.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("loaded", "shown", "typed", "hidden"),
    [
        ("a\nb", "a\nb", ["a\nbc", "a\nb"], [True, False, True]),
        # The browser shows CRLF as LF, which is not an edit.
        ("a\r\nb", "a\nb", ["a\nb"], [True, True]),
        # A browser may restore an edit before the script runs.
        ("a", "a changed", [], [False]),
    ],
)
def test_the_highlights_are_flagged_as_stale_only_after_an_edit(
    loaded: str, shown: str, typed: list[str], hidden: list[bool]
) -> None:
    assert run(page="review", loaded=loaded, shown=shown, typed=typed)["seen"] == hidden


def test_the_waiting_page_moves_only_when_the_status_changes() -> None:
    pages = Pages()
    same = {"status": 200, "body": pages.waiting(SessionStatus.PREPARING, "token")}
    changed = {"status": 200, "body": pages.waiting(SessionStatus.APPROVED, "token")}

    outcome = run(
        page="waiting",
        html=same["body"],
        replies=[same, None, same, {"status": 502, "body": "bad gateway"}, changed],
    )

    assert outcome["seen"] == [
        {"moves": 0, "offline": False},
        {"moves": 0, "offline": True},
        {"moves": 0, "offline": False},
        {"moves": 0, "offline": True},
        {"moves": 1, "offline": False},
        {"pending": 0, "stopped": False},
    ]
    assert outcome["moves"] == ["/review"]
    assert {r["url"] for r in outcome["requests"]} == {"/review"}


def test_the_waiting_page_moves_on_to_a_final_page() -> None:
    pages = Pages()

    outcome = run(
        page="waiting",
        html=pages.waiting(SessionStatus.APPROVED, "token"),
        replies=[{"status": 200, "body": pages.final(SessionStatus.EXPIRED)}],
    )

    assert outcome["moves"] == ["/review"]


@pytest.mark.parametrize(
    ("reply", "asked"),
    [
        ({"status": 403, "body": "{}"}, 1),
        ({"status": 409, "body": "{}"}, 1),
        ({"status": 502, "body": "bad gateway"}, 20),
        ({"status": 200, "body": None}, 20),
        ({"status": 200, "body": CUT_OFF}, 20),
        (None, 20),
    ],
)
def test_the_waiting_page_stops_asking_a_vault_that_is_gone(
    reply: dict[str, object] | None, asked: int
) -> None:
    html = Pages().waiting(SessionStatus.PREPARING, "token")

    outcome = run(page="waiting", html=html, replies=[reply] * 30)

    assert len(outcome["requests"]) == asked
    assert outcome["seen"][-1] == {"pending": 0, "stopped": True}
