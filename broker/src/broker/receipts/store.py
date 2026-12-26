import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID

from contracts import Receipt


class SqliteReceiptStore:
    """The `ReceiptStore` kept in one SQLite file.

    Calls run one at a time, in the order they were made.
    """

    def __init__(self, path: Path) -> None:
        # A single thread keeps SQLite off the event loop, and no later save can overtake another.
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="receipts")
        self._connection = sqlite3.connect(path, check_same_thread=False)
        with self._connection:
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS receipts "
                "(session_id TEXT PRIMARY KEY, receipt TEXT NOT NULL)"
            )

    async def save(self, receipt: Receipt) -> None:
        """Safe to call twice for one session; the later receipt wins."""
        await asyncio.get_running_loop().run_in_executor(self._thread, self._save, receipt)

    async def get(self, session_id: UUID) -> Receipt | None:
        return await asyncio.get_running_loop().run_in_executor(self._thread, self._get, session_id)

    def close(self) -> None:
        """Finish the calls already made, then close the file. Safe to call twice."""
        self._thread.shutdown()
        self._connection.close()

    def _save(self, receipt: Receipt) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT OR REPLACE INTO receipts VALUES (?, ?)",
                (str(receipt.session_id), receipt.model_dump_json()),
            )

    def _get(self, session_id: UUID) -> Receipt | None:
        row = self._connection.execute(
            "SELECT receipt FROM receipts WHERE session_id = ?", (str(session_id),)
        ).fetchone()
        return None if row is None else Receipt.model_validate_json(row[0])
