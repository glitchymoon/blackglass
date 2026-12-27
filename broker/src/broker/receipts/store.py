import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Self
from uuid import UUID

from contracts import Receipt


class SqliteReceiptStore:
    """The `ReceiptStore` kept in one SQLite file.

    Calls run one at a time, in the order they were made.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._opened: tuple[ThreadPoolExecutor, sqlite3.Connection] | None = None

    def open(self) -> Self:
        """Open the file, and create it if it is new. A closed store can be opened again."""
        # Receipts name employees, so other accounts on this machine must not read the file.
        self._path.touch(mode=0o600)
        self._path.chmod(0o600)  # `touch` leaves the mode of an existing file alone
        connection = sqlite3.connect(self._path, check_same_thread=False)
        try:
            with connection:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS receipts "
                    "(session_id TEXT PRIMARY KEY, receipt TEXT NOT NULL)"
                )
        except BaseException:
            connection.close()
            raise
        # A single thread keeps SQLite off the event loop, and no later save can overtake another.
        thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="receipts")
        self._opened = thread, connection
        return self

    async def save(self, receipt: Receipt) -> None:
        """Safe to call twice for one session; the later receipt wins."""
        thread, connection = self._file()
        await asyncio.get_running_loop().run_in_executor(thread, _save, connection, receipt)

    async def get(self, session_id: UUID) -> Receipt | None:
        thread, connection = self._file()
        return await asyncio.get_running_loop().run_in_executor(
            thread, _get, connection, session_id
        )

    def close(self) -> None:
        """Finish the calls already made, then close the file. Safe to call twice."""
        if self._opened is None:
            return
        (thread, connection), self._opened = self._opened, None
        thread.shutdown()
        connection.close()

    def _file(self) -> tuple[ThreadPoolExecutor, sqlite3.Connection]:
        if self._opened is None:
            raise RuntimeError("the receipts file is not open")
        return self._opened


def _save(connection: sqlite3.Connection, receipt: Receipt) -> None:
    with connection:
        connection.execute(
            "INSERT OR REPLACE INTO receipts VALUES (?, ?)",
            (str(receipt.session_id), receipt.model_dump_json()),
        )


def _get(connection: sqlite3.Connection, session_id: UUID) -> Receipt | None:
    row = connection.execute(
        "SELECT receipt FROM receipts WHERE session_id = ?", (str(session_id),)
    ).fetchone()
    return None if row is None else Receipt.model_validate_json(row[0])
