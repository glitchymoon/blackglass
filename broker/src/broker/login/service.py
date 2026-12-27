import asyncio
import hashlib
import hmac
import secrets
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Final
from uuid import UUID

from fastapi import HTTPException, Request, status

from broker.login.employees import Employee, is_visitor
from broker.login.guesses import GuessLimiter
from broker.login.hashing import hash_token, password_matches, random_password_hash

SESSION_COOKIE: Final = "__Host-session"
SESSION_SECONDS: Final = 8 * 60 * 60

_ATTEMPTS_PER_EMPLOYEE: Final = 5
# Across all employee IDs, or made-up IDs would each bring attempts of their own.
_ATTEMPTS_PER_ADDRESS: Final = 20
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


def _login_first(request: Request) -> HTTPException:
    next_path = safe_next(request.url.path)
    return HTTPException(
        status.HTTP_303_SEE_OTHER,
        headers={
            "Location": f"/login?next={next_path}" if next_path else "/login",
            "Cache-Control": "no-store",
        },
    )


def ask_visitor_to_log_in(request: Request, employee_id: str) -> None:
    """Call this before refusing a page as not theirs.

    A visitor of the demo may be an employee who then opened a link from their AI tool. The answer
    is the same whether the page exists or not.

    Raises:
        HTTPException: This is a visitor. It leads to the login page.
    """
    if is_visitor(employee_id):
        raise _login_first(request)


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
        self._limiter = GuessLimiter(_ATTEMPTS_PER_EMPLOYEE, clock)
        self._known_limiter = GuessLimiter(_ATTEMPTS_PER_EMPLOYEE, clock)
        self._address_limiter = GuessLimiter(_ATTEMPTS_PER_ADDRESS, clock)
        self._checks = ThreadPoolExecutor(_CHECKS_AT_ONCE, thread_name_prefix="login")
        self._places = threading.BoundedSemaphore(_CHECKS_AT_ONCE + _CHECKS_WAITING)
        # Strangers cannot fill this one, so they cannot keep a known browser waiting.
        self._known_checks = ThreadPoolExecutor(1, thread_name_prefix="known-login")

    async def require(self, request: Request) -> str:
        employee_id = self.current(request)
        if employee_id is None:
            raise _login_first(request)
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
        if known:
            limiter, key = self._known_limiter, employee_id
            if not limiter.allow(key):
                raise TooManyAttemptsError
            check = self._known_checks.submit(password_matches, password, password_hash)
        else:
            limiter, key = self._limiter, (employee_id, address)
            # First of all, so that attempts nobody has time for leave no trace in the limiters.
            if not self._places.acquire(blocking=False):
                raise TooManyAttemptsError
            try:
                if not self._address_limiter.allow(address) or not limiter.allow(key):
                    raise TooManyAttemptsError
                check = self._checks.submit(password_matches, password, password_hash)
            except BaseException:
                self._places.release()
                raise
            check.add_done_callback(lambda _: self._places.release())
        # Shielded, because the work goes on when a visitor leaves and has to keep its place.
        matches = await asyncio.shield(asyncio.wrap_future(check))
        if employee is None or not matches:
            return None

        limiter.forget(key)
        return SignedIn(session=self._start(employee.id), known_browser=proof)

    def sign_in_visitor(self, visitor_id: str) -> str:
        """Start a login that needed no password, and return its cookie.

        Raises:
            ValueError: The ID could be an employee's.
        """
        if not is_visitor(visitor_id):
            raise ValueError("only a visitor can log in without a password")
        return self._start(visitor_id)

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
