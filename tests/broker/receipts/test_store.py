"""The SQLite receipt store, on a real file."""

import asyncio
import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from broker.interfaces import ReceiptStore
from broker.receipts import ReceiptSettings, SqliteReceiptStore
from contracts import Receipt, SessionStatus, ValueKind


def make_receipt(session_id: UUID | None = None, *, blocked: int = 0) -> Receipt:
    return Receipt(
        session_id=session_id or uuid4(),
        employee_id="employee-1",
        status=SessionStatus.CLOSED,
        hidden_values={ValueKind.COMPANY: 2, ValueKind.SECRET: 1},
        clues_flagged=3,
        approvals_blocked=blocked,
        approved_at=datetime(2026, 12, 27, 14, 5, 9, tzinfo=UTC),
        drill_blocked=True,
    )


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "receipts.db"


@pytest.fixture
def store(path: Path) -> Iterator[SqliteReceiptStore]:
    store = SqliteReceiptStore(path).open()
    yield store
    store.close()


@pytest.mark.parametrize(
    "receipt",
    [
        make_receipt(),
        Receipt(
            session_id=uuid4(),
            employee_id="employee-2",
            status=SessionStatus.FAILED,
            hidden_values={},
            clues_flagged=0,
            approvals_blocked=0,
        ),
    ],
    ids=["every field set", "every optional field empty"],
)
def test_a_receipt_survives_closing_and_reopening(path: Path, receipt: Receipt) -> None:
    first: ReceiptStore = SqliteReceiptStore(path).open()
    asyncio.run(first.save(receipt))
    assert isinstance(first, SqliteReceiptStore)
    first.close()

    second = SqliteReceiptStore(path).open()
    try:
        assert asyncio.run(second.get(receipt.session_id)) == receipt
    finally:
        second.close()


def test_other_accounts_on_the_machine_cannot_read_the_file(
    store: SqliteReceiptStore, path: Path
) -> None:
    asyncio.run(store.save(make_receipt()))

    assert path.stat().st_mode & 0o777 == 0o600


def test_a_file_others_could_read_becomes_private(path: Path) -> None:
    path.touch()
    path.chmod(0o644)

    SqliteReceiptStore(path).open().close()

    assert path.stat().st_mode & 0o777 == 0o600


def test_an_unknown_session_has_no_receipt(store: SqliteReceiptStore) -> None:
    asyncio.run(store.save(make_receipt()))

    assert asyncio.run(store.get(uuid4())) is None


def test_the_later_receipt_wins(store: SqliteReceiptStore) -> None:
    first = make_receipt(blocked=1)
    second = make_receipt(first.session_id, blocked=2)

    async def scenario() -> Receipt | None:
        await store.save(first)
        await store.save(second)
        return await store.get(first.session_id)

    assert asyncio.run(scenario()) == second


def test_the_later_of_two_overlapping_saves_wins(path: Path, store: SqliteReceiptStore) -> None:
    session_id = uuid4()
    receipts = [make_receipt(session_id, blocked=number) for number in range(10)]
    # Holding the file's lock makes every save wait, so that they all overlap.
    blocker = sqlite3.connect(path)
    blocker.execute("BEGIN EXCLUSIVE")

    async def scenario() -> Receipt | None:
        saves = [asyncio.create_task(store.save(receipt)) for receipt in receipts]
        await asyncio.sleep(0.05)
        blocker.rollback()
        await asyncio.gather(*saves)
        return await store.get(session_id)

    try:
        assert asyncio.run(scenario()) == receipts[-1]
    finally:
        blocker.close()


def test_parallel_saves_and_reads_all_succeed(store: SqliteReceiptStore) -> None:
    receipts = [make_receipt(blocked=number) for number in range(200)]

    async def scenario() -> list[Receipt | None]:
        await asyncio.gather(
            *(store.save(receipt) for receipt in receipts),
            *(store.get(receipt.session_id) for receipt in receipts),
        )
        return await asyncio.gather(*(store.get(receipt.session_id) for receipt in receipts))

    assert asyncio.run(scenario()) == receipts


def test_waiting_for_the_file_does_not_stall_the_event_loop(
    path: Path, store: SqliteReceiptStore
) -> None:
    receipt = make_receipt()
    blocker = sqlite3.connect(path)
    blocker.execute("BEGIN EXCLUSIVE")

    async def scenario() -> None:
        save = asyncio.create_task(store.save(receipt))
        await asyncio.sleep(0.05)
        # A save on the loop itself would have run to its end, or its lock timeout, by now.
        assert not save.done()
        blocker.rollback()
        await save

    try:
        asyncio.run(scenario())
    finally:
        blocker.close()


def test_only_the_receipt_fields_are_stored(path: Path, store: SqliteReceiptStore) -> None:
    receipt = make_receipt()
    asyncio.run(store.save(receipt))

    reader = sqlite3.connect(path)
    try:
        tables = reader.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        [(session_id, stored)] = reader.execute("SELECT * FROM receipts").fetchall()
    finally:
        reader.close()

    assert tables == [("receipts",)]
    assert session_id == str(receipt.session_id)
    assert set(json.loads(stored)) == set(Receipt.model_fields)


def test_closing_twice_is_safe(path: Path) -> None:
    store = SqliteReceiptStore(path).open()

    store.close()
    store.close()


def test_closing_finishes_the_saves_already_made(path: Path) -> None:
    receipts = [make_receipt() for _ in range(20)]
    store = SqliteReceiptStore(path).open()

    async def scenario() -> None:
        saves = [asyncio.create_task(store.save(receipt)) for receipt in receipts]
        await asyncio.sleep(0)
        store.close()
        await asyncio.gather(*saves)

    asyncio.run(scenario())

    reopened = SqliteReceiptStore(path).open()
    try:
        assert all(asyncio.run(reopened.get(each.session_id)) == each for each in receipts)
    finally:
        reopened.close()


def test_the_file_path_is_a_setting(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    monkeypatch.setenv("BROKER_RECEIPTS_PATH", str(path))

    assert ReceiptSettings().path == path  # pyright: ignore[reportCallIssue]


def test_the_file_path_has_no_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BROKER_RECEIPTS_PATH", raising=False)

    # A default would quietly put receipts wherever the broker happened to start.
    with pytest.raises(ValidationError):
        ReceiptSettings()  # pyright: ignore[reportCallIssue]
