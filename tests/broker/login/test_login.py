"""Who gets logged in, for how long, and what a guesser learns."""

import asyncio
import hashlib
import re
import threading
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import pytest
from fastapi import HTTPException, Request
from tests.broker.login.standins import ALICE, BOB, PASSWORDS, TOKENS, Broker, Browser, employees

from broker.interfaces import EmployeeLogin
from broker.login import PasswordLogin
from broker.login.guesses import GuessLimiter
from broker.login.service import TooManyAttemptsError, safe_next

SESSION = "__Host-session"
KNOWN = "__Host-known-browser"
WRONG = "not-the-password"


def test_logs_in_with_the_right_password(browser: Browser) -> None:
    assert not browser.is_logged_in()

    response = browser.log_in(ALICE)

    assert response.headers["location"] == "/login"
    page = browser.get("/login").text
    assert "You are logged in" in page
    assert ALICE in page


@pytest.mark.parametrize(
    ("employee_id", "password"),
    [
        (ALICE, WRONG),
        (ALICE, ""),
        (ALICE, PASSWORDS[BOB]),
        (ALICE, PASSWORDS[ALICE] + " "),
        ("", ""),
        ("employee-3", PASSWORDS[ALICE]),
        (ALICE, employees()[0].password_hash),
    ],
)
def test_refuses_anything_else(browser: Browser, employee_id: str, password: str) -> None:
    response = browser.try_password(employee_id, password)

    assert response.status_code == 401
    assert "set-cookie" not in response.headers
    assert not browser.is_logged_in()


def test_the_cookies_are_locked_down(browser: Browser) -> None:
    cookies = browser.log_in(ALICE).headers.get_list("set-cookie")

    assert [cookie.split("=")[0] for cookie in cookies] == [SESSION, KNOWN]
    for cookie in cookies:
        attributes = {part.strip().lower() for part in cookie.split(";")[1:]}
        assert {"httponly", "secure", "samesite=lax", "path=/"} <= attributes
        assert not any(attribute.startswith("domain") for attribute in attributes)
    assert "Max-Age=28800" in cookies[0]


def test_each_login_gets_a_new_cookie_and_ends_the_old_one(broker: Broker) -> None:
    with broker.browser() as browser, broker.browser() as thief:
        browser.log_in(ALICE)
        old = browser.client.cookies[SESSION]
        browser.log_in(ALICE)

        assert browser.client.cookies[SESSION] != old
        thief.client.cookies.set(SESSION, old)
        assert not thief.is_logged_in()


def test_a_cookie_set_before_login_is_not_adopted(browser: Browser) -> None:
    browser.client.cookies.set(SESSION, "planted", domain="broker.example")

    response = browser.log_in(ALICE)

    assert f"{SESSION}=planted" not in response.headers["set-cookie"]


def test_a_login_ends_after_eight_hours(broker: Broker, browser: Browser) -> None:
    browser.log_in(ALICE)
    broker.clock.now += 8 * 60 * 60 - 1
    assert browser.is_logged_in()

    broker.clock.now += 1

    assert not browser.is_logged_in()
    assert SESSION in browser.client.cookies, "the server must decide, not the browser"


def test_logging_out_ends_the_login_on_the_server(broker: Broker, browser: Browser) -> None:
    browser.log_in(ALICE)
    cookie = browser.client.cookies[SESSION]

    response = browser.post("/login/end")

    assert response.headers["location"] == "/login"
    assert SESSION not in browser.client.cookies
    with broker.browser() as thief:
        thief.client.cookies.set(SESSION, cookie)
        assert not thief.is_logged_in()


# Cross-site posting


@pytest.mark.parametrize("site", ["cross-site", "same-site", "none", "", None])
def test_forms_work_only_from_the_broker_s_own_pages(browser: Browser, site: str | None) -> None:
    fields = {"employee_id": ALICE, "password": PASSWORDS[ALICE]}

    response = browser.post("/login", site, **fields)

    assert response.status_code == 403
    assert "set-cookie" not in response.headers

    browser.log_in(ALICE)
    assert browser.post("/login/end", site).status_code == 403
    assert browser.is_logged_in()


# Guessing


def test_guessing_stops_after_five_and_resumes_a_minute_later(
    broker: Broker, browser: Browser
) -> None:
    for _ in range(5):
        assert browser.try_password(ALICE, WRONG).status_code == 401

    blocked = browser.try_password(ALICE, PASSWORDS[ALICE])
    assert blocked.status_code == 429
    assert blocked.headers["retry-after"] == "60"
    broker.clock.now += 59
    assert browser.try_password(ALICE, PASSWORDS[ALICE]).status_code == 429
    broker.clock.now += 1
    # Trying while blocked must not have made it longer.
    assert browser.try_password(ALICE, PASSWORDS[ALICE]).status_code == 303


def test_an_attacker_elsewhere_does_not_block_the_employee(broker: Broker) -> None:
    with broker.browser("192.0.2.1") as browser, broker.browser("198.51.100.7") as attacker:
        answers = [attacker.try_password(ALICE, WRONG).status_code for _ in range(6)]
        assert answers == [401] * 5 + [429]

        browser.log_in(ALICE)


def test_a_browser_used_before_is_not_blocked_from_the_same_address(broker: Broker) -> None:
    # Behind a proxy, everyone can seem to have one address.
    with broker.browser() as browser, broker.browser() as attacker:
        browser.log_in(ALICE)
        browser.post("/login/end")
        answers = [attacker.try_password(ALICE, WRONG).status_code for _ in range(6)]
        assert answers == [401] * 5 + [429]

        browser.log_in(ALICE)


def test_a_known_browser_cannot_guess_freely_either(broker: Broker, browser: Browser) -> None:
    browser.log_in(ALICE)
    # For the employee it belongs to, and for another one.
    for employee_id in (ALICE, BOB):
        answers = [browser.try_password(employee_id, WRONG).status_code for _ in range(6)]
        assert answers == [401] * 5 + [429]
    # Alice's cookie bought no attempts on Bob beyond those of any browser at this address.
    with broker.browser() as other:
        assert other.try_password(BOB, WRONG).status_code == 429


def test_an_unknown_employee_looks_like_a_known_one(
    browser: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    work: list[Any] = []
    scrypt = hashlib.scrypt

    def counted(*args: Any, **costs: Any) -> bytes:
        costs.pop("salt")
        work.append(costs)
        return scrypt(*args, salt=b"made-up", **costs)

    monkeypatch.setattr(hashlib, "scrypt", counted)

    known = [browser.try_password(ALICE, WRONG) for _ in range(6)]
    known_work, work = work, []
    unknown = [browser.try_password("employee-3", WRONG) for _ in range(6)]

    assert [r.status_code for r in known] == [401] * 5 + [429]
    assert [(r.status_code, r.text) for r in known] == [(r.status_code, r.text) for r in unknown]
    assert len(known_work) == 5
    assert work == known_work


def test_hashing_stays_off_the_event_loop(
    browser: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    scrypt = hashlib.scrypt
    on_loop: list[bool] = []

    def watched(*args: Any, **kwargs: Any) -> bytes:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            on_loop.append(False)
        else:
            on_loop.append(True)
        return scrypt(*args, **kwargs)

    monkeypatch.setattr(hashlib, "scrypt", watched)

    browser.log_in(ALICE)

    assert on_loop == [False]


async def refused(login: PasswordLogin, *guesses: tuple[str, str]) -> int:
    """Send all guesses at once and count those that were turned away unchecked."""
    results = await asyncio.gather(
        *(login.sign_in(who, WRONG, known_browser="", address=address) for who, address in guesses),
        return_exceptions=True,
    )
    return sum(isinstance(result, TooManyAttemptsError) for result in results)


def test_made_up_employees_share_the_attempts_of_their_address() -> None:
    guesses = [(f"nobody-{i}", "198.51.100.7") for i in range(30)]

    assert asyncio.run(refused(PasswordLogin(employees()), *guesses)) == 10


def test_a_flood_from_everywhere_is_cut_off_but_a_known_browser_gets_through() -> None:
    async def flood() -> None:
        login = PasswordLogin(employees())
        alice = PASSWORDS[ALICE]
        first = await login.sign_in(ALICE, alice, known_browser="", address="192.0.2.1")
        assert first is not None

        guesses = [(f"nobody-{i}", f"198.51.100.{i}") for i in range(30)]
        turned_away = asyncio.create_task(refused(login, *guesses))
        await asyncio.sleep(0.01)
        again = await login.sign_in(
            ALICE, alice, known_browser=first.known_browser, address="198.51.100.7"
        )

        assert again is not None
        # It did not have to wait for the strangers before it.
        assert not turned_away.done()
        assert await turned_away == 8

    asyncio.run(flood())


def test_a_visitor_who_leaves_still_counts_until_the_check_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    go_on = threading.Event()

    def slow(*_: object) -> bool:
        return not go_on.wait(10)

    monkeypatch.setattr("broker.login.service.password_matches", slow)

    async def leave() -> int:
        login = PasswordLogin(employees())
        running = [
            asyncio.create_task(
                login.sign_in(f"nobody-{i}", WRONG, known_browser="", address=f"192.0.2.{i}")
            )
            for i in range(2)
        ]
        await asyncio.sleep(0.05)
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        turned_away = asyncio.create_task(
            refused(login, *((f"other-{i}", f"198.51.100.{i}") for i in range(25)))
        )
        await asyncio.sleep(0.05)
        go_on.set()
        return await turned_away

    try:
        # Two threads are still busy, so only the 20 waiting places were free.
        assert asyncio.run(leave()) == 5
    finally:
        go_on.set()


def test_a_full_limiter_forgets_the_oldest_and_still_lets_new_visitors_in() -> None:
    limiter = GuessLimiter(1, lambda: 0.0)
    for i in range(1000):
        assert limiter.allow(i)

    assert limiter.allow("new")
    assert not limiter.allow("new")
    assert not limiter.allow(1)
    assert limiter.allow(0)


def test_waiting_visitors_who_leave_keep_their_places(monkeypatch: pytest.MonkeyPatch) -> None:
    go_on = threading.Event()

    def slow(*_: object) -> bool:
        return not go_on.wait(10)

    monkeypatch.setattr("broker.login.service.password_matches", slow)

    async def leave() -> int:
        login = PasswordLogin(employees())
        waiting = [
            asyncio.create_task(refused(login, (f"nobody-{i}", f"192.0.2.{i}"))) for i in range(22)
        ]
        await asyncio.sleep(0.05)
        for task in waiting:
            task.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)
        turned_away = await refused(login, *((f"o-{i}", f"198.51.100.{i}") for i in range(5)))
        go_on.set()
        return turned_away

    try:
        assert asyncio.run(leave()) == 5
    finally:
        go_on.set()


def test_a_refused_or_failed_attempt_gives_its_place_back() -> None:
    async def attempts() -> bool:
        login = PasswordLogin(employees())
        # 20 are checked and 40 are over the limit of their address.
        for _ in range(3):
            await refused(login, *((f"nobody-{i}", "192.0.2.1") for i in range(20)))
        broken = PasswordLogin(employees())
        broken._checks.shutdown()  # pyright: ignore[reportPrivateUsage]
        for i in range(30):
            with pytest.raises(RuntimeError):
                await refused_raising(broken, f"192.0.2.{i}")
        signed_in = await login.sign_in(
            ALICE, PASSWORDS[ALICE], known_browser="", address="192.0.2.9"
        )
        return signed_in is not None

    assert asyncio.run(attempts())


async def refused_raising(login: PasswordLogin, address: str) -> None:
    await login.sign_in(ALICE, WRONG, known_browser="", address=address)


def test_parallel_guesses_all_count() -> None:
    async def guess() -> list[Any]:
        login = PasswordLogin(employees())
        return await asyncio.gather(
            *(
                login.sign_in(ALICE, WRONG, known_browser="", address="198.51.100.7")
                for _ in range(10)
            ),
            return_exceptions=True,
        )

    results = asyncio.run(guess())

    assert sum(result is None for result in results) == 5


def test_large_forms_are_refused_unread(browser: Browser) -> None:
    assert browser.try_password(ALICE, "x" * 10_000).status_code == 413
    response = browser.try_password(ALICE, "x" * 300)
    assert response.status_code == 422
    assert "xxx" not in response.text


# MCP tokens


def test_a_token_gives_the_same_employee_as_the_login(broker: Broker, browser: Browser) -> None:
    login: EmployeeLogin = broker.login

    for employee_id in (ALICE, BOB):
        browser.log_in(employee_id)
        cookie = f"{SESSION}={browser.client.cookies[SESSION]}".encode()
        request = Request({"type": "http", "headers": [(b"cookie", cookie)]})

        assert asyncio.run(login.require(request)) == employee_id
        assert login.employee_for_mcp_token(TOKENS[employee_id]) == employee_id


@pytest.mark.parametrize(
    "token", ["", "unknown", PASSWORDS[ALICE], employees()[0].mcp_token_hash, ALICE]
)
def test_other_text_is_not_a_token(broker: Broker, token: str) -> None:
    assert broker.login.employee_for_mcp_token(token) is None


def test_a_token_is_not_a_browser_login(broker: Broker, browser: Browser) -> None:
    path = f"/sessions/{broker.sessions.put(ALICE)}"
    token = TOKENS[ALICE]

    assert browser.try_password(ALICE, token).status_code == 401
    assert browser.get(path, Authorization=f"Bearer {token}").status_code == 303
    browser.client.cookies.set(SESSION, token)
    assert browser.get(path).status_code == 303


def test_a_browser_login_is_not_a_token(broker: Broker, browser: Browser) -> None:
    browser.log_in(ALICE)

    assert broker.login.employee_for_mcp_token(browser.client.cookies[SESSION]) is None


# Where a login leads


@pytest.mark.parametrize("kind", ["sessions", "receipts"])
def test_a_login_returns_to_the_page_asked_for(browser: Browser, kind: str) -> None:
    path = f"/{kind}/{uuid4()}"

    page = browser.get(f"/login?next={path}").text
    assert f'name="next" value="{path}"' in page
    again = browser.try_password(ALICE, WRONG, next=path).text
    assert f'name="next" value="{path}"' in again
    response = browser.try_password(ALICE, PASSWORDS[ALICE], next=path)

    assert response.headers["location"] == path
    assert browser.get(f"/login?next={path}").headers["location"] == path


ID = "6f1f64c5-1a0e-4c53-9c39-0a3f8f7f2b11"


@pytest.mark.parametrize(
    "path",
    [
        "https://evil.example/",
        f"https://evil.example/sessions/{ID}",
        f"//evil.example/sessions/{ID}",
        f"/\\evil.example/sessions/{ID}",
        f"\\\\evil.example/sessions/{ID}",
        f"//sessions/{ID}",
        f"sessions/{ID}",
        f"/sessions/{ID}/",
        f"/sessions/{ID}/../../login",
        f"/sessions/{ID}?a=b",
        f"/sessions/{ID}#a",
        f"/sessions/{ID}@evil.example",
        "/sessions/",
        "/login",
        "/mcp",
        "javascript:alert(1)",
        "/sessions/\r\nSet-Cookie: a=b",
        '"><script>alert(1)</script>',
    ],
)
def test_no_other_address_is_kept(browser: Browser, path: str) -> None:
    assert safe_next(path) is None

    page = browser.client.get("/login", params={"next": path})

    assert page.status_code == 200
    assert 'name="next"' not in page.text
    assert "evil" not in page.text
    assert "alert" not in page.text


def test_a_login_leads_nowhere_else(browser: Browser) -> None:
    path = f"//evil.example/sessions/{ID}"

    assert browser.try_password(ALICE, PASSWORDS[ALICE], next=path).headers["location"] == "/login"
    assert browser.client.get("/login", params={"next": path}).status_code == 200


def test_odd_spellings_of_an_id_come_out_plain() -> None:
    for spelling in (ID.upper(), f"{{{ID}}}", f"urn:uuid:{ID}", ID.replace("-", "")):
        assert safe_next(f"/sessions/{spelling}") == f"/sessions/{ID}"


def test_require_leads_other_pages_to_a_plain_login() -> None:
    login = PasswordLogin(employees())
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "https",
            "server": ("broker.example", 443),
            "path": "//evil.example",
            "query_string": b"",
            "headers": [],
        }
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(login.require(request))

    assert error.value.status_code == 303
    assert error.value.headers == {"Location": "/login", "Cache-Control": "no-store"}


# Pages


def test_login_pages_are_locked_down(browser: Browser) -> None:
    show: list[Callable[[], Any]] = [
        lambda: browser.get("/login"),
        lambda: browser.try_password(ALICE, WRONG),
        lambda: browser.log_in(ALICE) and browser.get("/login"),
    ]
    for page in show:
        response = page()
        assert response.headers["content-security-policy"] == (
            "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; "
            "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        )
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert not re.search(r"<style|style=|<script>|\son\w+=|https?://", response.text)


def test_serves_only_the_two_assets(browser: Browser) -> None:
    types = {"enter.js": "text/javascript", "page.css": "text/css"}
    for name, media_type in types.items():
        response = browser.get(f"/login/assets/{name}")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith(media_type)
    assert browser.get("/login/assets/..%2Fservice.py").status_code in {404, 422}
    assert browser.get("/login/assets/service.py").status_code == 422
