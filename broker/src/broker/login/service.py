import asyncio
import hashlib
import hmac
import secrets
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Final
from uuid import UUID

from fastapi import HTTPException, Request, status

from broker.login.employees import Employee
from broker.login.guesses import GuessLimiter
from broker.login.hashing import hash_token, password_matches, random_password_hash

SESSION_COOKIE: Final = "__Host-session"
SESSION_SECONDS: Final = 8 * 60 * 60

# Each check needs 32 MB and a processor, so few run at once and few may wait.
_CHECKS_AT_ONCE: Final = 2
_CHECKS_WAITING: Final = 20


class TooManyAttemptsError(Exception):
    """The password was not checked. Trying again within the minute will not help."""


@dataclass(frozen=True)
class SignedIn:
    session: str = field(repr=False)
    known_browser: str = field(repr=False)


@dataclass(frozen=True)
class _LoginSession:
    employee_id: str
    ends_at: float


def safe_next(path: str) -> str | None:
    """Return the address of a session or receipt page on this broker, or None.

    The result is put together here and never copied, so it cannot lead anywhere else.
    """
    match path.split("/"):
        case ["", "sessions" | "receipts" as kind, identifier]:
            try:
                return f"/{kind}/{UUID(identifier)}"
            except ValueError:
                return None
        case _:
            return None


class PasswordLogin:
    """Satisfies `EmployeeLogin`. The app needs exactly one: logins are kept in its memory."""

    def __init__(
        self, employees: Sequence[Employee], clock: Callable[[], float] = time.time
    ) -> None:
        self._employees = {employee.id: employee for employee in employees}
        self._ids_by_token_hash = {employee.mcp_token_hash: employee.id for employee in employees}
        self._nobodys_hash = random_password_hash()
        self._clock = clock
        self._sessions: dict[str, _LoginSession] = {}
        self._limiter = GuessLimiter(clock)
        self._turn = asyncio.Semaphore(_CHECKS_AT_ONCE)
        self._checks = 0

    async def require(self, request: Request) -> str:
        employee_id = self.current(request)
        if employee_id is None:
            next_path = safe_next(request.url.path)
            raise HTTPException(
                status.HTTP_303_SEE_OTHER,
                headers={
                    "Location": f"/login?next={next_path}" if next_path else "/login",
                    "Cache-Control": "no-store",
                },
            )
        return employee_id

    def employee_for_mcp_token(self, token: str) -> str | None:
        return self._ids_by_token_hash.get(hash_token(token))

    def current(self, request: Request) -> str | None:
        """Return who is logged in, if anyone."""
        session = self._sessions.get(request.cookies.get(SESSION_COOKIE, ""))
        if session is None or self._clock() >= session.ends_at:
            return None
        return session.employee_id

    async def sign_in(
        self, employee_id: str, password: str, *, known_browser: str, address: str
    ) -> SignedIn | None:
        """Check the password and start a login. None means that the ID or password is wrong.

        Raises:
            TooManyAttemptsError: Nothing was checked.
        """
        employee = self._employees.get(employee_id)
        password_hash = employee.password_hash if employee else self._nobodys_hash
        proof = _browser_proof(password_hash)
        # A browser this employee has used before gets attempts of its own. Otherwise a stranger
        # could use them all up, minute after minute, and keep the employee out.
        known = secrets.compare_digest(known_browser.encode(), proof.encode())
        key = (employee_id, None if known else address)
        if self._checks >= _CHECKS_AT_ONCE + _CHECKS_WAITING and not known:
            raise TooManyAttemptsError
        if not self._limiter.allow(key):
            raise TooManyAttemptsError

        self._checks += 1
        try:
            async with self._turn:
                matches = await asyncio.to_thread(password_matches, password, password_hash)
        finally:
            self._checks -= 1
        if employee is None or not matches:
            return None
        self._limiter.forget(key)
        return SignedIn(session=self._start(employee.id), known_browser=proof)

    def sign_out(self, request: Request) -> None:
        self._sessions.pop(request.cookies.get(SESSION_COOKIE, ""), None)

    def _start(self, employee_id: str) -> str:
        now = self._clock()
        self._sessions = {k: s for k, s in self._sessions.items() if now < s.ends_at}
        cookie = secrets.token_urlsafe(32)
        self._sessions[cookie] = _LoginSession(employee_id, now + SESSION_SECONDS)
        return cookie


def _browser_proof(password_hash: str) -> str:
    """Survives a restart without being stored, and stops working when the password changes."""
    return hmac.new(password_hash.encode(), b"known browser", hashlib.sha256).hexdigest()
