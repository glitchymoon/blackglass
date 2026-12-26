"""Two made-up employees, stores that live in memory, and a browser for the login pages."""

import re
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cache
from uuid import UUID, uuid4

import httpx2
from fastapi import FastAPI
from fastapi.testclient import TestClient

from broker.errors import register_error_handlers
from broker.interfaces import ReceiptStore, Session, SessionStore, VaultAccess
from broker.login import Ed25519TicketSigner, PasswordLogin, create_login_router
from broker.login.employees import Employee
from broker.login.hashing import hash_password, hash_token
from contracts import Receipt, SessionStatus

ALICE, BOB = "employee-1", "employee-2"
PASSWORDS = {ALICE: "sample-winter-lamp", BOB: "sample-summer-door"}
TOKENS = {ALICE: "sample-token-one", BOB: "sample-token-two"}
VAULT_ORIGIN = "https://http--bg-v-s-0123--default--example.sprites.app"
BROKER_TOKEN = "sample-broker-token"  # noqa: S105


# Hashing is slow on purpose, so all tests share the result.
@cache
def employees() -> tuple[Employee, ...]:
    return tuple(
        Employee(
            id=name,
            password_hash=hash_password(PASSWORDS[name]),
            mcp_token_hash=hash_token(TOKENS[name]),
        )
        for name in (ALICE, BOB)
    )


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


class MemorySessions(SessionStore):
    def __init__(self) -> None:
        self._sessions: dict[UUID, Session] = {}

    async def add(self, session: Session) -> None:
        self._sessions[session.session_id] = session

    async def get(self, session_id: UUID) -> Session | None:
        return self._sessions.get(session_id)

    async def list_all(self) -> list[Session]:
        return list(self._sessions.values())

    async def remove(self, session_id: UUID) -> None:
        self._sessions.pop(session_id, None)

    def put(self, employee_id: str, base_url: str = VAULT_ORIGIN) -> UUID:
        session_id = uuid4()
        vault = VaultAccess(base_url=base_url, token=BROKER_TOKEN)
        self._sessions[session_id] = Session(session_id, employee_id, vault)
        return session_id


class MemoryReceipts(ReceiptStore):
    def __init__(self) -> None:
        self._receipts: dict[UUID, Receipt] = {}
        self.reads: list[UUID] = []

    async def save(self, receipt: Receipt) -> None:
        self._receipts[receipt.session_id] = receipt

    async def get(self, session_id: UUID) -> Receipt | None:
        self.reads.append(session_id)
        return self._receipts.get(session_id)

    def put(self, employee_id: str, session_id: UUID | None = None) -> UUID:
        session_id = session_id or uuid4()
        self._receipts[session_id] = Receipt(
            session_id=session_id,
            employee_id=employee_id,
            status=SessionStatus.CLOSED,
            hidden_values={},
            clues_flagged=0,
            approvals_blocked=0,
        )
        return session_id


@dataclass
class Broker:
    clock: Clock = field(default_factory=Clock)
    sessions: MemorySessions = field(default_factory=MemorySessions)
    receipts: MemoryReceipts = field(default_factory=MemoryReceipts)
    signer: Ed25519TicketSigner = field(default_factory=Ed25519TicketSigner)
    login: PasswordLogin = field(init=False)
    app: FastAPI = field(init=False)

    def __post_init__(self) -> None:
        self.login = PasswordLogin(employees(), self.clock)
        self.app = FastAPI()
        register_error_handlers(self.app)
        self.app.include_router(
            create_login_router(self.login, self.signer, self.sessions, self.receipts)
        )

    @contextmanager
    def browser(self, address: str = "192.0.2.1") -> Generator["Browser"]:
        with TestClient(
            self.app,
            # HTTPS, or the client would not send back a `Secure` cookie.
            base_url="https://broker.example",
            follow_redirects=False,
            client=(address, 50000),
        ) as client:
            yield Browser(client)


class Browser:
    def __init__(self, client: TestClient) -> None:
        self.client = client

    def get(self, path: str, **headers: str) -> httpx2.Response:
        return self.client.get(path, headers=headers)

    def post(self, path: str, site: str | None = "same-origin", **fields: str) -> httpx2.Response:
        headers = {} if site is None else {"Sec-Fetch-Site": site}
        return self.client.post(path, data=fields, headers=headers)

    def try_password(self, employee_id: str, password: str, **fields: str) -> httpx2.Response:
        return self.post("/login", employee_id=employee_id, password=password, **fields)

    def log_in(self, employee_id: str) -> httpx2.Response:
        response = self.try_password(employee_id, PASSWORDS[employee_id])
        assert response.status_code == 303, response.text
        return response

    def is_logged_in(self) -> bool:
        return "You are logged in" in self.get("/login").text


def ticket_in(html: str) -> str:
    match = re.search(r'name="ticket" value="([^"]+)"', html)
    assert match, "the page has no ticket"
    return match[1]
