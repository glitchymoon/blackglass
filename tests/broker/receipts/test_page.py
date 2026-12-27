"""`GET /receipts/<session_id>` on the broker app, with a stand-in login."""

import asyncio
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException, Request, status
from fastapi.testclient import TestClient

from broker.app import create_base_app
from broker.receipts import SqliteReceiptStore, receipts_router
from contracts import Receipt, SessionStatus, ValueKind

POLICY = (
    "default-src 'none'; style-src 'self'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'"
)
HOSTILE = '<script>alert("x")</script><img src=x onerror=alert(1)>&amp;{{ 7*7 }}'


class FakeLogin:
    """Signs in whoever the `x-employee` header names."""

    async def require(self, request: Request) -> str:
        employee_id = request.headers.get("x-employee")
        if employee_id is None:
            raise HTTPException(status.HTTP_303_SEE_OTHER, headers={"Location": "/login"})
        return employee_id

    def employee_for_mcp_token(self, token: str) -> str | None:
        return None


class Page(HTMLParser):
    """The tags of a page, and its text as a reader sees it."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self._words: list[str] = []
        self.feed(html)
        self.close()
        self.text = " ".join(" ".join(self._words).split())

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data: str) -> None:
        self._words.append(data)


def make_receipt(
    *,
    session_id: UUID | None = None,
    employee_id: str = "employee-1",
    status: SessionStatus = SessionStatus.CLOSED,
    hidden_values: dict[ValueKind, int] | None = None,
    clues_flagged: int = 0,
    approvals_blocked: int = 0,
    approved_at: datetime | None = None,
    drill_blocked: bool | None = None,
) -> Receipt:
    return Receipt(
        session_id=session_id or uuid4(),
        employee_id=employee_id,
        status=status,
        hidden_values=hidden_values or {},
        clues_flagged=clues_flagged,
        approvals_blocked=approvals_blocked,
        approved_at=approved_at,
        drill_blocked=drill_blocked,
    )


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteReceiptStore]:
    store = SqliteReceiptStore(tmp_path / "receipts.db").open()
    yield store
    store.close()


@pytest.fixture
def client(store: SqliteReceiptStore) -> Iterator[TestClient]:
    app = create_base_app()
    app.include_router(receipts_router(store, FakeLogin()))
    with TestClient(app, follow_redirects=False) as client:
        yield client


def read(client: TestClient, store: SqliteReceiptStore, receipt: Receipt) -> Page:
    """Save a receipt and read its page as the employee it names."""
    asyncio.run(store.save(receipt))
    response = client.get(
        f"/receipts/{receipt.session_id}", headers={"x-employee": receipt.employee_id}
    )
    assert response.status_code == 200
    return Page(response.text)


def test_the_named_employee_sees_the_receipt(client: TestClient, store: SqliteReceiptStore) -> None:
    receipt = make_receipt()
    asyncio.run(store.save(receipt))

    response = client.get(f"/receipts/{receipt.session_id}", headers={"x-employee": "employee-1"})

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-security-policy"] == POLICY
    text = Page(response.text).text
    assert "Blackglass" in text
    assert str(receipt.session_id) in text
    assert "This receipt keeps no document text." in text


def test_everyone_else_gets_the_same_404(client: TestClient, store: SqliteReceiptStore) -> None:
    receipt = make_receipt()
    asyncio.run(store.save(receipt))
    someone_else = {"x-employee": "employee-2"}
    owner = {"x-employee": "employee-1"}

    answers = [
        client.get(f"/receipts/{receipt.session_id}", headers=someone_else),
        client.get(f"/receipts/{uuid4()}", headers=someone_else),
        client.get(f"/receipts/{uuid4()}", headers=owner),
        client.get("/receipts/not-a-session", headers=owner),
        client.get(f"/receipts/{receipt.session_id}x", headers=owner),
        client.get(f"/receipts/{'0' * 4000}", headers=owner),
    ]

    seen = {(a.status_code, a.content, tuple(sorted(a.headers.items()))) for a in answers}
    assert len(seen) == 1
    assert answers[0].status_code == 404
    assert answers[0].json() == {"detail": "Not Found"}
    assert answers[0].headers["cache-control"] == "no-store"


@pytest.mark.parametrize("path", ["saved", "unknown", "not-a-session"])
def test_without_a_login_every_path_leads_to_the_login(
    client: TestClient, store: SqliteReceiptStore, path: str
) -> None:
    receipt = make_receipt()
    asyncio.run(store.save(receipt))
    target = {"saved": str(receipt.session_id), "unknown": str(uuid4())}.get(path, path)

    response = client.get(f"/receipts/{target}")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert "employee-1" not in response.text


def test_the_page_loads_only_its_own_stylesheet(
    client: TestClient, store: SqliteReceiptStore
) -> None:
    page = read(client, store, make_receipt(hidden_values={ValueKind.PERSON: 1}))

    assert not {tag for tag, _ in page.tags} & {"script", "style", "img", "iframe", "form"}
    names = {name for _, attrs in page.tags for name in attrs}
    assert not [name for name in names if name == "style" or name.startswith("on")]
    assert not names & {"src", "srcset", "action"}
    assert [attrs["href"] for _, attrs in page.tags if "href" in attrs] == ["/receipts/receipt.css"]


def test_the_stylesheet_is_served_without_a_login(client: TestClient) -> None:
    response = client.get("/receipts/receipt.css")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/css; charset=utf-8"
    assert response.headers["cache-control"] == "no-store"
    assert "prefers-color-scheme: dark" in response.text
    assert not re.search(r"url\(|@import|https?:", response.text)


@pytest.mark.parametrize(
    ("session_status", "headline", "release"),
    [
        (SessionStatus.PREPARING, "Being prepared", "No release was recorded."),
        (SessionStatus.IN_REVIEW, "Waiting for review", "No release was recorded."),
        (SessionStatus.APPROVED, "Approved", "The AI tool was allowed to read the approved text."),
        (SessionStatus.ANSWERED, "Answered", "The AI tool was allowed to read the approved text."),
        (SessionStatus.CLOSED, "Finished", "The AI tool was allowed to read the approved text."),
        (SessionStatus.REJECTED, "Rejected by the employee", "Nothing was released to the AI."),
        (SessionStatus.EXPIRED, "Expired", "Nothing was released to the AI."),
        (SessionStatus.FAILED, "Failed", "Nothing was released to the AI."),
    ],
)
def test_every_status_is_put_in_plain_words(
    client: TestClient,
    store: SqliteReceiptStore,
    session_status: SessionStatus,
    headline: str,
    release: str,
) -> None:
    page = read(client, store, make_receipt(status=session_status))

    assert f"Blackglass receipt {headline} " in page.text
    assert release in page.text
    said = [
        text
        for text in ("released to the AI", "No release", "allowed to read")
        if text in page.text
    ]
    assert len(said) == 1
    unfinished = session_status in {
        SessionStatus.PREPARING,
        SessionStatus.IN_REVIEW,
        SessionStatus.APPROVED,
        SessionStatus.ANSWERED,
    }
    assert ("from before the session ended" in page.text) == unfinished


def test_a_session_that_expired_after_approval_did_release_text(
    client: TestClient, store: SqliteReceiptStore
) -> None:
    approved_at = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)

    page = read(client, store, make_receipt(status=SessionStatus.EXPIRED, approved_at=approved_at))

    assert "The AI tool was allowed to read the approved text." in page.text
    assert "Nothing" not in page.text


def test_empty_fields_say_so(client: TestClient, store: SqliteReceiptStore) -> None:
    text = read(client, store, make_receipt(status=SessionStatus.REJECTED)).text

    assert "Values hidden None recorded" in text
    assert "Clues pointed out 0 " in text
    assert "Approvals stopped by the leak check 0 " in text
    assert "Approved Never approved" in text
    assert "Isolation test Not run" in text


def test_a_missing_approval_time_is_not_called_never_approved(
    client: TestClient, store: SqliteReceiptStore
) -> None:
    text = read(client, store, make_receipt(status=SessionStatus.CLOSED)).text

    assert "Approved Time not recorded" in text


def test_counts_are_shown_by_kind(client: TestClient, store: SqliteReceiptStore) -> None:
    receipt = make_receipt(
        hidden_values={kind: number for number, kind in enumerate(ValueKind, start=11)},
        clues_flagged=4,
        approvals_blocked=2,
    )

    text = read(client, store, receipt).text

    assert (
        "Values hidden Company names 11 People's names 12 Amounts of money 13 "
        "Email addresses 14 Phone numbers 15 Dates of birth 16 Passwords and keys 17 "
    ) in text
    assert "Clues pointed out 4 " in text
    assert "Approvals stopped by the leak check 2 " in text


def test_a_kind_with_nothing_hidden_is_not_listed(
    client: TestClient, store: SqliteReceiptStore
) -> None:
    text = read(client, store, make_receipt(hidden_values={ValueKind.EMAIL: 1})).text

    assert "Email addresses 1 " in text
    assert "Company names" not in text


def test_the_approval_time_is_shown_in_utc(client: TestClient, store: SqliteReceiptStore) -> None:
    india = timezone(timedelta(hours=5, minutes=30))
    approved_at = datetime(2027, 1, 1, 3, 7, tzinfo=india)

    text = read(client, store, make_receipt(approved_at=approved_at)).text

    assert "Approved 31 December 2026 at 21:37 UTC" in text


def test_an_impossible_approval_time_does_not_break_the_page(
    client: TestClient, store: SqliteReceiptStore
) -> None:
    approved_at = datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=14)))

    text = read(client, store, make_receipt(approved_at=approved_at)).text

    assert "Time not recorded" in text


@pytest.mark.parametrize(
    ("blocked", "words"),
    [
        (True, "Passed: the vault could not reach the internet"),
        (False, "Failed: the vault could reach the internet"),
    ],
)
def test_the_isolation_test_result_is_shown(
    client: TestClient, store: SqliteReceiptStore, blocked: bool, words: str
) -> None:
    text = read(client, store, make_receipt(drill_blocked=blocked)).text

    assert f"Isolation test {words} " in text
    assert "Not run" not in text


def test_a_hostile_employee_id_shows_as_plain_text(
    client: TestClient, store: SqliteReceiptStore
) -> None:
    page = read(client, store, make_receipt(employee_id=HOSTILE))

    assert f"Employee {HOSTILE} Session" in page.text
    assert not {tag for tag, _ in page.tags} & {"script", "img"}
