"""Every status change, every refused one, and changes that race with slow work."""

import gc
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import FunctionType, ModuleType

import pytest
from tests.fakes import samples
from tests.vault.session.conftest import Vault
from tests.vault.session.standins import BROKER, CLUE, HIDDEN, Pause

from contracts import MAX_DOCUMENT_BYTES, Receipt, ReleaseResponse, SessionStatus

S = SessionStatus
APPROVED_TEXT = samples.read("approved.txt")
LIFETIME = timedelta(minutes=30)

# What each status allows. Everything else must answer 409 and change nothing.
ALLOWED = {
    S.IN_REVIEW: {"approve", "reject"},
    S.APPROVED: {"answer"},
    S.ANSWERED: {"finish"},
}
ACTIONS = ["ingest", "answer", "approve", "reject", "finish"]
FINAL = [S.CLOSED, S.REJECTED, S.EXPIRED, S.FAILED]


def fail() -> None:
    raise RuntimeError("John Smith")


@pytest.mark.parametrize(
    ("status", "action"),
    [(s, a) for s, allowed in ALLOWED.items() for a in ACTIONS if a not in allowed],
)
def test_a_wrong_status_is_refused_and_changes_nothing(
    vault: Vault, status: SessionStatus, action: str
) -> None:
    employee = vault.reach(status)
    before = vault.release()

    if action == "ingest":
        assert vault.ingest() == 409
    elif action == "answer":
        assert vault.answer() == 409
    else:
        assert employee.post(action, text=APPROVED_TEXT)[0] == 409

    assert vault.release() == before


@pytest.mark.parametrize("final", FINAL)
def test_a_final_status_refuses_everything(vault: Vault, final: SessionStatus) -> None:
    employee = vault.reach(S.APPROVED if final is S.EXPIRED else final)
    if final is S.EXPIRED:
        vault.clock.now += LIFETIME
    vault.drill.during = fail  # The drill must not even start.

    assert vault.release() == ReleaseResponse(status=final)
    assert (vault.ingest(), vault.answer()) == (409, 409)
    for action in ["approve", "reject", "finish", "drill"]:
        assert employee.post(action, text=APPROVED_TEXT)[0] == 409
    assert vault.enter().page() == {"page": "final", "status": final}
    assert vault.release() == ReleaseResponse(status=final)


@pytest.mark.parametrize("action", ["approve", "reject", "finish"])
def test_nothing_can_be_decided_while_preparing(vault: Vault, action: str) -> None:
    vault.engine.before["mask"] = pause = Pause()
    vault.ingest()
    employee = vault.enter()

    assert employee.page()["status"] == "preparing"
    assert employee.post(action, text=APPROVED_TEXT)[0] == 409
    assert employee.post("drill")[0] == 200
    assert vault.answer() == 409
    pause.resume.set()


def test_masking_does_not_hold_up_other_requests(vault: Vault) -> None:
    vault.engine.before["mask"] = pause = Pause()
    vault.ingest()
    assert pause.reached.wait(5)

    assert vault.release() == ReleaseResponse(status=S.PREPARING)
    receipt = Receipt.model_validate(vault.client.get("/receipt", headers=BROKER).json())
    assert (receipt.hidden_values, receipt.clues_flagged) == ({}, 0)

    pause.resume.set()
    vault.wait_until(S.IN_REVIEW)


def test_a_document_that_cannot_be_masked_fails_the_session(vault: Vault) -> None:
    employee = vault.reach(S.FAILED)

    assert employee.page() == {"page": "final", "status": "failed"}


def test_the_exact_edited_text_is_released(vault: Vault) -> None:
    employee = vault.reach(S.IN_REVIEW)
    edited = "  Edited \u00e9\U0001f600 & <b>=+%\n\n[COMPANY_1]\t\n"

    assert employee.post("approve", text=edited.replace("\n", "\r\n"))[0] == 303

    assert vault.release() == ReleaseResponse(status=S.APPROVED, text=edited)


def test_a_document_of_the_maximum_size_can_be_approved(vault: Vault) -> None:
    employee = vault.reach(S.IN_REVIEW)
    text = "[COMPANY_1]\n\u00e9" * 100_000

    assert employee.post("approve", text=text)[0] == 303

    assert vault.release().text == text


def test_a_leak_stays_in_review_and_shows_the_edit(vault: Vault) -> None:
    employee = vault.reach(S.IN_REVIEW)
    assert employee.page()["clues"] != {"findings": [], "used_model": True}

    response = vault.client.post(
        "/review/approve", data={"csrf": employee.csrf, "text": "Signed\r\nby John Smith"}
    )

    page = response.json()
    assert response.status_code == 422
    assert page["text"] == "Signed\nby John Smith"
    assert [leak["start"] for leak in page["leaks"]] == [10]
    assert page["clues"] == {"findings": [], "used_model": True}, "clues no longer line up"
    assert page["csrf"] == employee.csrf
    assert vault.release() == ReleaseResponse(status=S.IN_REVIEW)
    assert employee.post("approve", text=APPROVED_TEXT)[0] == 303


def test_a_failed_leak_check_releases_nothing(vault: Vault) -> None:
    employee = vault.reach(S.IN_REVIEW)
    vault.engine.before["find_leaks"] = fail

    assert employee.post("approve", text=APPROVED_TEXT)[0] == 500

    assert vault.release() == ReleaseResponse(status=S.IN_REVIEW)


def test_pages_show_what_belongs_to_the_status(vault: Vault) -> None:
    employee = vault.reach(S.IN_REVIEW)
    review = employee.page()
    employee.post("approve", text=APPROVED_TEXT)
    waiting = employee.page()
    vault.answer()
    answer = employee.page()

    assert (review["page"], review["text"]) == ("review", samples.read("masked.txt"))
    assert (review["task"], review["leaks"]) == ("Summarize the risks in the contract.", [])
    assert (waiting["page"], waiting["status"]) == ("waiting", "approved")
    assert (answer["page"], answer["original"]) == ("answer", samples.read("contract.txt"))
    assert answer["approved_text"] == APPROVED_TEXT
    assert answer["answer"] == {"text": samples.read("restored.txt"), "warnings": []}


@pytest.mark.parametrize(
    ("reach", "action", "final"),
    [(S.IN_REVIEW, "reject", "rejected"), (S.ANSWERED, "finish", "closed")],
)
def test_ending_a_session_returns_the_final_page(
    vault: Vault, reach: SessionStatus, action: str, final: str
) -> None:
    status, page = vault.reach(reach).post(action)

    assert (status, page) == (200, f'{{"page": "final", "status": "{final}"}}')


@pytest.mark.parametrize("blocked", [True, False])
def test_the_last_drill_result_is_on_the_receipt(vault: Vault, blocked: bool) -> None:
    employee = vault.reach(S.IN_REVIEW)
    employee.post("drill")
    vault.drill.blocked = blocked

    status, body = employee.post("drill")

    assert (status, body) == (200, f'{{"blocked":{str(blocked).lower()}}}')
    assert vault.client.get("/receipt", headers=BROKER).json()["drill_blocked"] is blocked


# Expiry


@pytest.mark.parametrize("reached", [S.IN_REVIEW, S.APPROVED, S.ANSWERED])
def test_expires_exactly_on_time(vault: Vault, reached: SessionStatus) -> None:
    employee = vault.reach(reached)

    vault.clock.now += LIFETIME - timedelta(microseconds=1)
    assert vault.release().status is reached
    vault.clock.now += timedelta(microseconds=1)

    # The page and the receipt compare the clock themselves, without `/release` going first.
    assert employee.page() == {"page": "final", "status": "expired"}
    assert vault.release() == ReleaseResponse(status=S.EXPIRED)


def test_the_receipt_compares_the_clock_too(vault: Vault) -> None:
    vault.reach(S.APPROVED)
    vault.clock.now += LIFETIME

    receipt = vault.client.get("/receipt", headers=BROKER).json()

    assert (receipt["status"], receipt["clues_flagged"]) == ("expired", 1)


def test_an_expired_session_stays_expired_if_the_clock_goes_back(vault: Vault) -> None:
    vault.reach(S.APPROVED)
    vault.clock.now += LIFETIME
    vault.release()
    vault.clock.now -= LIFETIME

    assert vault.release() == ReleaseResponse(status=S.EXPIRED)


@pytest.mark.parametrize("failing", [False, True])
def test_expiry_during_masking_throws_the_result_away(vault: Vault, failing: bool) -> None:
    pause = Pause()

    def hook() -> None:
        pause()
        if failing:
            fail()

    vault.engine.before["mask"] = hook
    vault.ingest()
    assert pause.reached.wait(5)
    vault.clock.now += LIFETIME
    pause.resume.set()

    assert not vault.clue_finder.started.wait(0.2), "the clue check got an expired document"
    vault.wait_until(S.EXPIRED)
    receipt = vault.client.get("/receipt", headers=BROKER).json()
    assert (receipt["status"], receipt["hidden_values"]) == ("expired", {})


def expire(vault: Vault) -> None:
    vault.clock.now += LIFETIME


@pytest.mark.parametrize("text", [APPROVED_TEXT, "Signed by John Smith"])
@pytest.mark.parametrize("final", [S.EXPIRED, S.REJECTED])
def test_an_approval_overtaken_during_the_leak_check_is_refused(
    vault: Vault, final: SessionStatus, text: str
) -> None:
    employee = vault.reach(S.IN_REVIEW)
    vault.engine.before["find_leaks"] = pause = Pause()

    with ThreadPoolExecutor() as pool:
        approval = pool.submit(employee.post, "approve", text=text)
        assert pause.reached.wait(5)
        if final is S.EXPIRED:
            expire(vault)
        else:
            assert employee.post("reject")[0] == 200
        pause.resume.set()

        assert approval.result()[0] == 409

    assert vault.release() == ReleaseResponse(status=final)
    receipt = vault.client.get("/receipt", headers=BROKER).json()
    assert (receipt["approved_at"], receipt["approvals_blocked"]) == (None, 0)


def test_only_one_of_two_simultaneous_approvals_counts(vault: Vault) -> None:
    employee = vault.reach(S.IN_REVIEW)
    csrf = employee.csrf
    vault.engine.before["find_leaks"] = pause = Pause()

    def approve(text: str) -> int:
        form = {"csrf": csrf, "text": text}
        return vault.client.post("/review/approve", data=form).status_code

    with ThreadPoolExecutor() as pool:
        first = pool.submit(approve, "first")
        assert pause.reached.wait(5)
        vault.engine.before.clear()
        assert approve("second") == 303
        pause.resume.set()
        assert first.result() == 409

    assert vault.release().text == "second"


def test_only_one_of_two_simultaneous_answers_counts(vault: Vault) -> None:
    employee = vault.reach(S.APPROVED)
    vault.engine.before["restore"] = pause = Pause()

    with ThreadPoolExecutor() as pool:
        first = pool.submit(vault.answer, "first")
        assert pause.reached.wait(5)
        vault.engine.before.clear()
        assert vault.answer("second") == 204
        pause.resume.set()
        assert first.result() == 409

    assert employee.page()["answer"] == {"text": "second", "warnings": []}


def test_an_answer_that_finishes_after_expiry_is_thrown_away(vault: Vault) -> None:
    employee = vault.reach(S.APPROVED)
    vault.engine.before["restore"] = lambda: expire(vault)

    assert vault.answer() == 409

    assert employee.page() == {"page": "final", "status": "expired"}


def test_a_drill_that_finishes_after_expiry_is_thrown_away(vault: Vault) -> None:
    employee = vault.reach(S.IN_REVIEW)
    vault.drill.during = lambda: expire(vault)

    assert employee.post("drill")[0] == 409

    assert vault.client.get("/receipt", headers=BROKER).json()["drill_blocked"] is None


def test_a_page_that_expires_while_rendering_is_not_shown(vault: Vault) -> None:
    employee = vault.reach(S.ANSWERED)
    vault.renderer.before = lambda: expire(vault)

    assert employee.page() == {"page": "final", "status": "expired"}


def test_a_blocked_edit_that_expires_while_rendering_is_not_shown(vault: Vault) -> None:
    employee = vault.reach(S.IN_REVIEW)
    csrf = employee.csrf
    vault.renderer.before = lambda: expire(vault)

    response = vault.client.post(
        "/review/approve", data={"csrf": csrf, "text": "Signed by John Smith"}
    )

    assert response.status_code == 409
    assert "John" not in response.text


# Nothing is left behind


MARKERS = [
    *(value.original for value in HIDDEN.values()),
    CLUE,
    "Summarize the risks",
    "Main risks",
]


def held_markers(root: object) -> set[str]:
    """Find document text in anything reachable from `root`.

    It follows what a function closes over, but not its globals: those lead to the test's constants.
    """
    seen: set[int] = set()
    found: set[str] = set()
    todo = [root]
    while todo:
        item = todo.pop()
        if id(item) in seen or isinstance(item, type | ModuleType):
            continue
        seen.add(id(item))
        if isinstance(item, FunctionType):
            todo += item.__closure__ or ()
            continue
        if isinstance(item, str | bytes):
            text = item if isinstance(item, str) else item.decode("latin-1")
            found |= {marker for marker in MARKERS if marker in text}
        todo += gc.get_referents(item)
    return found


@pytest.mark.parametrize("last", [S.IN_REVIEW, S.APPROVED, S.ANSWERED])
def test_an_expired_vault_holds_no_document_data(vault: Vault, last: SessionStatus) -> None:
    vault.reach(last)
    assert held_markers(vault.app), "the search must find text while there is some"

    expire(vault)
    vault.release()

    assert not held_markers(vault.app)


@pytest.mark.parametrize("final", [S.CLOSED, S.REJECTED, S.FAILED])
def test_a_finished_vault_holds_no_document_data(vault: Vault, final: SessionStatus) -> None:
    vault.reach(final)

    assert not held_markers(vault.app)


def test_masking_that_finishes_after_expiry_leaves_nothing_behind(vault: Vault) -> None:
    vault.engine.before["mask"] = lambda: expire(vault)

    vault.ingest()

    # Without asking for the status, because that alone would drop the text.
    deadline = time.monotonic() + 5
    while held_markers(vault.app):
        assert time.monotonic() < deadline, "the vault kept the text after it expired"
        time.sleep(0.01)


def test_expiry_stops_a_clue_check_that_is_still_running(vault: Vault) -> None:
    vault.clue_finder.never_returns = True
    vault.ingest()
    assert vault.clue_finder.started.wait(5)
    assert held_markers(vault.app)

    expire(vault)
    vault.wait_until(S.EXPIRED)

    assert vault.clue_finder.stopped.wait(5)
    assert not held_markers(vault.app)


@pytest.mark.parametrize("action", ["approve", "reject", "finish"])
def test_a_click_after_expiry_shows_the_final_page(vault: Vault, action: str) -> None:
    employee = vault.reach(SessionStatus.IN_REVIEW)
    vault.clock.now += timedelta(minutes=30)

    status, page = employee.post(action, text="late")

    assert status == 409
    assert json.loads(page) == {"page": "final", "status": "expired"}


def test_a_document_of_the_maximum_size_can_be_approved_as_the_page_sends_it(vault: Vault) -> None:
    employee = vault.reach(SessionStatus.IN_REVIEW)
    # Masking can make a text this much longer, and URL encoding would not fit the limit.
    text = "[COMPANY_1]\r\n" * (MAX_DOCUMENT_BYTES // 2)

    response = vault.client.post(
        "/review/approve", files={"csrf": (None, employee.csrf), "text": (None, text)}
    )

    assert response.status_code == 303
    assert vault.release().text == text.replace("\r\n", "\n")


@pytest.mark.parametrize("used_model", [True, False])
def test_the_review_page_knows_whether_names_were_checked(vault: Vault, used_model: bool) -> None:
    vault.name_finder.used_model = used_model
    assert vault.reach(S.IN_REVIEW).page()["names_used_model"] is used_model
