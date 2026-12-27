"""The public page, in the broker as it is deployed. Only Box, Fly.io and the vaults are fakes."""

import asyncio
import re
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import httpx2
import pytest
from pydantic import ValidationError
from tests.broker.login.standins import ALICE, BOB, PASSWORDS, employees, ticket_in
from tests.broker.mcp.harness import call, eventually, serve
from tests.broker.mcp.test_real_parts import Stall
from tests.broker.test_whole_broker import World, ai, browser
from tests.fakes import samples

from broker.demo import trials
from broker.login import PasswordLogin
from broker.login import __main__ as login_command
from broker.login.employees import Employee
from broker.mcp import service
from contracts import SessionStatus

pytestmark = pytest.mark.usefixtures("settings")
BUTTON = "Try it with a sample contract"


@pytest.fixture(autouse=True)
def demo_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROKER_DEMO_ENABLED", "true")
    monkeypatch.setenv("BROKER_DEMO_ANSWER_FILE", str(samples.DEMO / "answer.txt"))
    monkeypatch.setattr(trials, "_POLL_SECONDS", 0.01)
    monkeypatch.setattr(service, "POLL_SECONDS", 0.01)


async def opened(get: Callable[[str], Awaitable[httpx2.Response]]) -> httpx2.Response:
    """Wait like the page does, and return what comes after it."""
    while True:
        response = await get("/demo")
        if response.status_code != 200:
            return response
        await asyncio.sleep(0.01)


class Visitor:
    """A browser. It keeps cookies by hand, because the client drops `Secure` ones over HTTP."""

    def __init__(self, client: httpx2.AsyncClient) -> None:
        self.client = client
        self.cookies: dict[str, str] = {}

    def _keep(self, response: httpx2.Response) -> httpx2.Response:
        for value in response.headers.get_list("set-cookie"):
            name, _, rest = value.partition("=")
            self.cookies[name] = rest.split(";")[0]
        return response

    async def get(self, path: str) -> httpx2.Response:
        return self._keep(await self.client.get(path, headers=self._headers()))

    async def press(self, site: str = "same-origin") -> httpx2.Response:
        headers = {**self._headers(), "Sec-Fetch-Site": site}
        return self._keep(await self.client.post("/demo", headers=headers))

    async def upload(
        self,
        content: bytes = b"Hello.",
        name: str = "note.txt",
        *,
        site: str = "same-origin",
        **names: str,
    ) -> httpx2.Response:
        headers = {**self._headers(), "Sec-Fetch-Site": site}
        files = {"document": (name, content, "text/plain")}
        response = await self.client.post("/demo/upload", files=files, data=names, headers=headers)
        return self._keep(response)

    async def upload_raw(
        self, body: bytes | AsyncGenerator[bytes], content_type: str
    ) -> httpx2.Response:
        """Send a body as it is. A generator goes in chunks, without a size."""
        headers = {**self._headers(), "Sec-Fetch-Site": "same-origin", "Content-Type": content_type}
        return self._keep(await self.client.post("/demo/upload", content=body, headers=headers))

    async def log_in(self, employee_id: str, next_path: str) -> httpx2.Response:
        form = {"employee_id": employee_id, "password": PASSWORDS[employee_id], "next": next_path}
        headers = {**self._headers(), "Sec-Fetch-Site": "same-origin"}
        return self._keep(await self.client.post("/login", data=form, headers=headers))

    def _headers(self) -> dict[str, str]:
        return {"Cookie": "; ".join(f"{name}={value}" for name, value in self.cookies.items())}

    async def review(self) -> str:
        response = await opened(self.get)
        assert response.status_code == 303, response.text
        assert response.headers["location"].startswith("/sessions/")
        return response.headers["location"]


@asynccontextmanager
async def visitor(base: str) -> AsyncGenerator[Visitor]:
    async with httpx2.AsyncClient(base_url=base, trust_env=False) as client:
        someone = Visitor(client)
        assert (await someone.get("/")).status_code == 200
        yield someone


def play(story: Callable[[World, str], Awaitable[None]]) -> World:
    async def run() -> World:
        world = World()
        async with asyncio.timeout(30), serve(world.app) as base:
            await story(world, base)
        return world

    return asyncio.run(run())


async def after_some_rounds(world: World) -> None:
    """Let the demo look at the vault a few more times."""
    seen = world.network.paths.count("/release")
    await eventually(lambda: world.network.paths.count("/release") > seen + 3)


@pytest.mark.parametrize("value", [None, "false"])
def test_without_the_demo_the_start_page_is_the_login(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("BROKER_DEMO_ENABLED")
    else:
        monkeypatch.setenv("BROKER_DEMO_ENABLED", value)
    monkeypatch.setenv("BROKER_DEMO_ANSWER_FILE", "missing.txt")

    async def story(world: World, base: str) -> None:
        async with httpx2.AsyncClient(base_url=base, trust_env=False) as client:
            home = await client.get("/")
            assert (home.status_code, home.headers["location"]) == (303, "/login")
            start = await client.post("/demo", headers={"Sec-Fetch-Site": "same-origin"})
            assert start.status_code == 404
        assert not world.vaults

    play(story)


def test_the_start_page_explains_and_starts_nothing() -> None:
    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone:
            page = await someone.get("/")
            assert BUTTON in page.text
            assert "made up" in page.text
            assert page.headers["cache-control"] == "no-store"
            assert "default-src 'none'" in page.headers["content-security-policy"]
            assert "<script" not in page.text
            assert "style=" not in page.text
            assert (await someone.get("/demo")).headers["location"] == "/"
        assert not world.fly.records

    play(story)


def test_a_visitor_gets_a_review_an_answer_and_a_receipt() -> None:
    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone:
            assert (await someone.press()).headers["location"] == "/demo"
            address = await someone.review()
            [vault] = world.vaults
            assert vault.ingested
            assert re.fullmatch(r"visitor-[0-9a-f]{32}", vault.ingested.employee_id)
            ticket_in((await someone.get(address)).text)
            assert "Return to your review" in (await someone.get("/")).text

            await after_some_rounds(world)
            assert vault.answer is None
            vault.approve("Acme Corp owes $2,000,000.")  # a leak, so it stays in review
            await after_some_rounds(world)
            assert vault.answer is None

            vault.approve(samples.read("approved.txt"))
            await eventually(lambda: vault.answer)
            assert vault.answer
            assert vault.answer.startswith(f"{trials.LABEL}\n\n")
            assert samples.read("answer.txt").strip() in vault.answer
            assert "https://broker.test/" in vault.answer

            vault.finish()
            await eventually(lambda: not world.fly.records, seconds=10)
            home = await someone.get("/")
            while "See your receipt" not in home.text:
                await asyncio.sleep(0.01)
                home = await someone.get("/")
            assert BUTTON in home.text
            receipt = await someone.get(address.replace("sessions", "receipts"))
            assert receipt.status_code == 200
            assert "No AI was connected" in receipt.text
            assert 'href="/"' in receipt.text

            # The place is free again, and the same visitor may take it.
            assert (await someone.press()).headers["location"] == "/demo"
            assert await someone.review() != address

    play(story)


@pytest.mark.parametrize("end", [SessionStatus.REJECTED, SessionStatus.EXPIRED])
def test_no_answer_without_an_approval(end: SessionStatus) -> None:
    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone:
            await someone.press()
            await someone.review()
            [vault] = world.vaults
            vault.end(end)
            await eventually(lambda: not world.fly.records, seconds=10)
            assert vault.answer is None
        assert "/answer" not in world.network.paths

    play(story)


def test_a_vault_that_fails_for_a_while_still_gets_its_answer(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone:
            await someone.press()
            await someone.review()
            [vault] = world.vaults
            failures = 0
            route = world.network.fault
            assert route

            async def fail(sent: httpx2.Request) -> httpx2.Response | None:
                nonlocal failures
                if sent.url.path in ("/release", "/answer") and failures < 6:
                    failures += 1
                    return httpx2.Response(500, text="Acme Corp")
                return await route(sent)

            world.network.fault = fail
            vault.approve(samples.read("approved.txt"))
            await eventually(lambda: vault.answer)
            assert failures == 6

    play(story)
    assert "Acme" not in caplog.text


def test_a_double_click_opens_one_session() -> None:
    async def story(world: World, base: str) -> None:
        stall = Stall(world.fly, "fork")
        async with visitor(base) as someone:
            # Sent before either answer could bring a login.
            first, second = await asyncio.gather(someone.press(), someone.press())
            assert [first.status_code, second.status_code] == [303, 303]
            await stall.reached.wait()
            waiting = await someone.get("/demo")
            assert "Starting your vault" in waiting.text
            assert 'http-equiv="refresh"' in waiting.text
            assert (await someone.press()).headers["location"] == "/demo"
        assert world.fly.calls.count("fork") == 1

    world = play(story)
    assert not world.fly.records, "stopping while a vault starts leaves nothing"


@pytest.mark.parametrize("places", [1, 2])
def test_simultaneous_starts_cannot_pass_the_limit(
    monkeypatch: pytest.MonkeyPatch, places: int
) -> None:
    monkeypatch.setenv("BROKER_DEMO_MAX_SESSIONS", str(places))

    async def story(world: World, base: str) -> None:
        async with visitor(base) as a, visitor(base) as b, visitor(base) as c, visitor(base) as d:
            everyone = (a, b, c, d)
            answers = await asyncio.gather(*(one.press() for one in everyone))
            admitted = [
                one
                for one, answer in zip(everyone, answers, strict=True)
                if answer.status_code == 303
            ]
            assert len(admitted) == places
            for one, answer in zip(everyone, answers, strict=True):
                if one not in admitted:
                    assert answer.status_code == 503
                    assert "Someone else is trying it" in answer.text
                    assert "set-cookie" not in answer.headers
            addresses = {await one.review() for one in admitted}
            assert len(addresses) == places == len(world.vaults)
            # A full house does not keep out someone who is already in.
            assert (await admitted[0].press()).headers["location"] == "/demo"
            # Nor does it touch an employee's own places.
            async with ai(base, ALICE) as tool:
                await call(tool, "request_document", description="contract", task="Sum up.")

    play(story)


def test_visitors_cannot_reach_each_other(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROKER_DEMO_MAX_SESSIONS", "2")

    async def story(world: World, base: str) -> None:
        async with visitor(base) as one, visitor(base) as two:
            await one.press()
            await two.press()
            addresses = [await one.review(), await two.review()]
            assert addresses[0] != addresses[1]
            for path in (addresses[0], addresses[0].replace("sessions", "receipts")):
                await sent_to_login(two, path)
            world.vaults[0].end(SessionStatus.REJECTED)
            world.vaults[1].end(SessionStatus.REJECTED)
            await eventually(lambda: not world.fly.records, seconds=10)
            receipt = addresses[0].replace("sessions", "receipts")
            assert (await one.get(receipt)).status_code == 200
            for path in (addresses[0], receipt):
                await sent_to_login(two, path)
            # What does not exist looks the same.
            for path in (f"/sessions/{uuid4()}", f"/receipts/{uuid4()}"):
                await sent_to_login(two, path)

    play(story)


async def sent_to_login(someone: Visitor, path: str) -> None:
    response = await someone.get(path)
    assert (response.status_code, response.headers["location"]) == (303, f"/login?next={path}")
    assert response.json() == {"detail": "See Other"}
    assert 'name="password"' in (await someone.get(response.headers["location"])).text


def test_an_employee_can_log_in_after_trying_the_demo() -> None:
    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone, ai(base, ALICE) as tool:
            await someone.press()
            own = await someone.review()
            link = await call(tool, "request_document", description="contract", task="Sum up.")
            address = f"/sessions/{link['session_id']}"
            await sent_to_login(someone, address)
            form = await someone.get("/login")
            assert 'name="password"' in form.text
            assert "visitor-" not in form.text

            answer = await someone.log_in(ALICE, address)
            assert (answer.status_code, answer.headers["location"]) == (303, address)
            ticket_in((await someone.get(address)).text)
            assert (await someone.get(own)).status_code == 404, "an employee is told so as before"

    play(story)


def test_an_employee_keeps_their_login() -> None:
    async def story(world: World, base: str) -> None:
        async with browser(base, ALICE) as alice:
            cookies = alice.headers["cookie"]
            assert ALICE in (await alice.get("/")).text
            started = await alice.post("/demo")
            assert started.headers["location"] == "/demo"
            assert "set-cookie" not in started.headers
            waiting = await opened(alice.get)
            assert (await alice.get(waiting.headers["location"])).status_code == 200
            assert alice.headers["cookie"] == cookies
        assert world.vaults[0].ingested
        assert world.vaults[0].ingested.employee_id == ALICE

    play(story)


def test_an_employee_with_too_many_reviews_is_told_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROKER_MCP_MAX_SESSIONS_PER_EMPLOYEE", "1")

    async def story(world: World, base: str) -> None:
        async with ai(base, BOB) as tool, browser(base, BOB) as bob:
            await call(tool, "request_document", description="contract", task="Sum up.")
            await bob.post("/demo")
            page = await opened(bob.get)
            assert page.status_code == 409
            assert "too many open reviews" in page.text
        assert len(world.vaults) == 1

    play(story)


def test_a_sample_that_cannot_be_opened_frees_the_place() -> None:
    async def story(world: World, base: str) -> None:
        document, world.source.document = world.source.document, None
        async with visitor(base) as one, visitor(base) as two:
            await one.press()
            page = await opened(one.get)
            assert page.status_code == 503
            assert "could not be opened" in page.text
            world.source.document = document
            assert (await two.press()).status_code == 303
            await two.review()

    play(story)


@pytest.mark.parametrize("how", ["slow", "refused"])
def test_a_failed_start_keeps_the_place_until_its_vault_is_gone(how: str) -> None:
    async def story(world: World, base: str) -> None:
        many = 10**6
        if how == "slow":
            world.fly.delayed_deletes = many
        else:
            world.fly.failed_deletes = many
        route = world.network.fault
        assert route

        async def fail(sent: httpx2.Request) -> httpx2.Response | None:
            if sent.url.path == "/ingest":
                return httpx2.Response(500)
            return await route(sent)

        world.network.fault = fail
        async with visitor(base) as one, visitor(base) as two:
            await one.press()
            assert (await opened(one.get)).status_code == 503
            assert len(world.fly.records) == 1
            assert "Someone else is trying it" in (await two.press()).text
            assert "being cleared away" in (await one.press()).text
            assert world.fly.calls.count("fork") == 1

            world.fly.delayed_deletes = world.fly.failed_deletes = 0
            world.network.fault = route
            await eventually(lambda: not world.fly.records, seconds=10)
            response = await two.press()
            while response.status_code != 303:
                await asyncio.sleep(0.01)
                response = await two.press()
            await two.review()

    play(story)


def test_only_the_page_itself_can_start_a_session() -> None:
    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone:
            for site in ("cross-site", "same-site", "none", ""):
                assert (await someone.press(site)).status_code == 403
            someone.cookies.clear()
            assert (await someone.press()).status_code == 400
        assert not world.fly.calls.count("fork")

    play(story)


def test_starts_from_one_address_are_limited() -> None:
    async def story(world: World, base: str) -> None:
        world.source.document = None  # so that every start fails at once
        async with visitor(base) as someone:
            for _ in range(5):
                assert (await someone.press()).status_code == 303
                assert (await opened(someone.get)).status_code == 503
            refused = await someone.press()
            assert refused.status_code == 429
            assert refused.headers["retry-after"] == "60"

    play(story)


def test_stopping_during_a_review_removes_the_vault_and_answers_nothing() -> None:
    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone:
            await someone.press()
            await someone.review()
            assert world.fly.records

    world = play(story)
    assert not world.fly.records
    assert "/answer" not in world.network.paths


def test_no_employee_can_have_the_id_of_a_visitor(capsys: pytest.CaptureFixture[str]) -> None:
    alice = employees()[0]
    with pytest.raises(ValidationError, match="kept for visitors"):
        Employee.model_validate(alice.model_dump() | {"id": "visitor-1"})
    with pytest.raises(SystemExit):
        login_command.main(["visitor-1"])
    assert "kept for the demo" in capsys.readouterr().err
    with pytest.raises(ValueError, match="only a visitor"):
        PasswordLogin(employees()).sign_in_visitor(ALICE)


def test_a_missing_answer_file_stops_startup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("BROKER_DEMO_ANSWER_FILE", str(tmp_path / "missing.txt"))
    with pytest.raises(FileNotFoundError):
        World()
