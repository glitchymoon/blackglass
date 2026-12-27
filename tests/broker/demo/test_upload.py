"""Uploads to the public page. Only Fly.io and the vaults are fakes; Box must never be asked."""

import asyncio
import gc
import logging
import tempfile
from collections.abc import AsyncGenerator, Awaitable, Callable
from pathlib import Path

import httpx2
import pytest
from fastapi import Request
from tests.broker.demo.test_demo import (
    BUTTON,
    after_some_rounds,
    opened,
    play,
    sent_to_login,
    visitor,
)
from tests.broker.login.standins import ALICE
from tests.broker.mcp.harness import eventually
from tests.broker.test_whole_broker import World, ai, browser
from tests.fakes.vault import FakeVault

from broker.demo import routes, trials, upload
from broker.demo.upload import MAX_FILE_BYTES, Problem, Upload
from broker.mcp import service
from contracts import AnswerRequest, CompanyTerm, SessionStatus, ValueKind

pytestmark = pytest.mark.usefixtures("settings")
WARNING = "Do not upload real confidential documents"
TEXT = b"Mara Quill of Fable Works owes 4,321 euros.\n"
APPROVED = "[PERSON_1] of [COMPANY_1] owes [AMOUNT_1]."
MULTIPART = "multipart/form-data; boundary=line"


@pytest.fixture(autouse=True)
def uploads_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    answer = tmp_path / "answer.txt"
    answer.write_text("The prepared answer.")
    monkeypatch.setenv("BROKER_DEMO_ENABLED", "true")
    monkeypatch.setenv("BROKER_DEMO_UPLOAD_ENABLED", "true")
    monkeypatch.setenv("BROKER_DEMO_ANSWER_FILE", str(answer))
    monkeypatch.setattr(FakeVault, "takes_any_document", True)
    monkeypatch.setattr(trials, "_POLL_SECONDS", 0.01)
    monkeypatch.setattr(service, "POLL_SECONDS", 0.01)


def assert_silent(caplog: pytest.LogCaptureFixture, *more: str) -> None:
    logged = caplog.text + "".join(str(vars(record)) for record in caplog.records)
    for hidden in ("Mara", "Fable", "4,321", "secret-title", *more):
        assert hidden not in logged


@pytest.mark.parametrize(
    ("demo", "uploads"), [("true", None), ("true", "false"), ("false", "true"), (None, "true")]
)
def test_uploads_are_off_unless_both_settings_are_on(
    monkeypatch: pytest.MonkeyPatch, demo: str | None, uploads: str | None
) -> None:
    for name, value in {"BROKER_DEMO_ENABLED": demo, "BROKER_DEMO_UPLOAD_ENABLED": uploads}.items():
        if value is None:
            monkeypatch.delenv(name)
        else:
            monkeypatch.setenv(name, value)

    async def story(world: World, base: str) -> None:
        async with httpx2.AsyncClient(base_url=base, trust_env=False) as client:
            home = await client.get("/")
            assert (home.status_code == 200) == (demo == "true")
            assert "upload" not in home.text.lower()
            files = {"document": ("note.txt", TEXT)}
            headers = {"Sec-Fetch-Site": "same-origin"}
            sent = await client.post("/demo/upload", files=files, headers=headers)
            assert sent.status_code == 404
        assert not world.fly.calls.count("fork")

    play(story)


def test_the_form_comes_with_a_warning_and_no_script() -> None:
    async def story(_world: World, base: str) -> None:
        async with visitor(base) as someone:
            page = await someone.get("/")
            assert page.text.index(BUTTON) < page.text.index(WARNING)
            assert page.text.index(WARNING) < page.text.index('type="file"')
            assert "100 KB" in page.text
            assert "<script" not in page.text
            assert "<style" not in page.text
            assert "style=" not in page.text
            policy = page.headers["content-security-policy"]
            assert "default-src 'none'; style-src 'self'; script-src 'self'" in policy

    play(story)


def test_an_upload_goes_to_its_vault_and_nowhere_else(
    caplog: pytest.LogCaptureFixture, settings: Path
) -> None:
    caplog.set_level(logging.DEBUG)

    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone:
            sent = await someone.upload(
                TEXT, "secret-title.txt", people="Mara Quill\r\n\r\n", companies=" Fable Works "
            )
            assert (sent.status_code, sent.headers["location"]) == (303, "/demo")
            address = await someone.review()
            [vault] = world.vaults
            assert vault.ingested
            assert vault.ingested.document == TEXT
            # The company's own list stays out, or uploads could be used to find out who is on it.
            assert vault.ingested.company_terms == (
                CompanyTerm(value="Mara Quill", kind=ValueKind.PERSON),
                CompanyTerm(value="Fable Works", kind=ValueKind.COMPANY),
            )
            assert not world.source.fetched
            pages = [sent, await someone.get(address), await someone.get("/")]

            await after_some_rounds(world)
            assert vault.answer is None
            vault.approve(APPROVED)
            await eventually(lambda: vault.answer)
            assert vault.answer
            assert vault.answer.startswith(f"{trials.UPLOAD_LABEL}\n\n")
            assert "- Person: [PERSON_1]\n- Company: [COMPANY_1]\n" in vault.answer
            assert "owes" not in vault.answer
            assert "The prepared answer" not in vault.answer
            assert "https://broker.test/" in vault.answer

            vault.finish()
            await eventually(lambda: not world.fly.records, seconds=10)
            receipt = await someone.get(address.replace("sessions", "receipts"))
            assert "No AI was connected" in receipt.text
            for page in (*pages, receipt):
                for hidden in ("Mara", "Fable", "4,321", "secret-title"):
                    assert hidden not in page.text + str(page.headers)

    play(story)
    assert_silent(caplog)
    for file in settings.parent.iterdir():
        assert b"Mara" not in file.read_bytes()


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (b"", Problem.EMPTY),
        (b"\xef\xbb\xbf \r\n\t", Problem.EMPTY),
        ("\u200b\n\u2060".encode(), Problem.EMPTY),
        (TEXT + b"\xff\xfe", Problem.NOT_UTF8),
        (TEXT.decode().encode("utf-16"), Problem.NOT_TEXT),
        (TEXT + b"\x00", Problem.NOT_TEXT),
        (b"\x7fELF" + TEXT, Problem.NOT_TEXT),
        (b"x" * (MAX_FILE_BYTES + 1), Problem.TOO_LARGE),
        (TEXT * 100_000, Problem.TOO_LARGE),
    ],
    ids=[
        "empty",
        "blank",
        "invisible",
        "not utf-8",
        "utf-16",
        "nul",
        "binary",
        "one too many",
        "4 MB",
    ],
)
def test_a_file_that_does_not_fit_gets_a_clear_page(
    caplog: pytest.LogCaptureFixture, content: bytes, problem: Problem
) -> None:
    caplog.set_level(logging.DEBUG)

    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone:
            refused = await someone.upload(content, "secret-title.txt")
            status, heading, _ = problem.value
            assert refused.status_code == status
            assert heading in refused.text
            assert "Back to the start" in refused.text
            assert "Mara" not in refused.text
            assert "set-cookie" not in refused.headers
            # It took no place.
            assert (await someone.upload()).status_code == 303
            await someone.review()
        assert world.fly.calls.count("fork") == 1

    play(story)
    assert_silent(caplog)


PEOPLE = b'--line\r\nContent-Disposition: form-data; name="people"\r\n\r\nMara Quill\r\n'


def part(name: str, content: bytes) -> bytes:
    return (
        f'--line\r\nContent-Disposition: form-data; name="document"; filename="{name}"\r\n\r\n'
    ).encode() + content


@pytest.mark.parametrize(
    ("body", "content_type", "problem"),
    [
        (part("contract.pdf", TEXT) + b"\r\n--line--\r\n", MULTIPART, Problem.NO_FILE),
        (part("", b"") + b"\r\n--line--\r\n", MULTIPART, Problem.NO_FILE),
        (b"--line--\r\n", MULTIPART, Problem.NO_FILE),
        (
            part("a.txt", TEXT) + b"\r\n" + PEOPLE + PEOPLE + b"--line--\r\n",
            MULTIPART,
            Problem.UNREADABLE,
        ),
        (
            part("a.txt", TEXT) + b"\r\n" + part("b.txt", TEXT) + b"\r\n--line--\r\n",
            MULTIPART,
            Problem.UNREADABLE,
        ),
        pytest.param(
            part("cut.txt", TEXT),
            MULTIPART,
            Problem.NO_FILE,
            # The form parser leaves its buffer in memory to be closed when it is thrown away.
            marks=pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning"),
        ),
        (b"--line\r\nMara Quill: x\r\n\r\n" + TEXT, MULTIPART, Problem.UNREADABLE),
        (TEXT, MULTIPART, Problem.UNREADABLE),
        (TEXT, "multipart/form-data", Problem.UNREADABLE),
        (b"document=Mara", "application/x-www-form-urlencoded", Problem.UNREADABLE),
        (TEXT, "text/plain", Problem.UNREADABLE),
    ],
)
def test_a_body_that_is_not_the_form_is_refused(
    caplog: pytest.LogCaptureFixture, body: bytes, content_type: str, problem: Problem
) -> None:
    caplog.set_level(logging.DEBUG)

    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone:
            refused = await someone.upload_raw(body, content_type)
            assert problem.value[1] in refused.text
            assert refused.status_code == 400
        assert not world.fly.calls.count("fork")

    play(story)
    assert_silent(caplog, "Found invalid character")


def test_the_largest_file_fits_and_never_touches_the_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object) -> None:
        raise AssertionError("the upload was written to disk")

    monkeypatch.setattr(tempfile.SpooledTemporaryFile, "rollover", refuse)
    content = b"\xef\xbb\xbf" + b"x" * (MAX_FILE_BYTES - 3)
    names = "\n".join(f"{number}" + "é" * 98 for number in range(10))

    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone:
            assert (await someone.upload(content, people=names)).status_code == 303
            await someone.review()
            assert world.vaults[0].ingested
            assert world.vaults[0].ingested.document == content
            assert len(world.vaults[0].ingested.company_terms) == 10

    play(story)


def test_a_chunked_body_without_a_size_is_cut_off_too() -> None:
    async def chunks() -> AsyncGenerator[bytes]:
        yield part("note.txt", b"")
        for _ in range(100):
            yield b"x" * 10_000

    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone:
            refused = await someone.upload_raw(chunks(), MULTIPART)
            assert refused.status_code == 413
            assert "too large" in refused.text
        assert not world.fly.calls.count("fork")

    play(story)


def test_an_endless_body_is_neither_kept_nor_read_to_the_end() -> None:
    sent = 0

    async def endless() -> AsyncGenerator[bytes]:
        nonlocal sent
        yield part("note.txt", b"")
        while True:
            sent += 50_000
            yield b"x" * 50_000

    async def run() -> None:
        headers = [(b"content-type", MULTIPART.encode())]
        request = Request({"type": "http", "headers": headers})
        body = endless()
        assert await upload.read_upload(request, body) is Problem.TOO_LARGE
        assert sent <= MAX_FILE_BYTES + 100_000
        await upload.discard(body)
        assert sent <= 11_000_000

    asyncio.run(run())


def test_an_upload_that_trickles_in_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(upload, "_READ_SECONDS", 0.05)

    async def trickle() -> AsyncGenerator[bytes]:
        yield part("note.txt", TEXT)
        await asyncio.sleep(1)
        yield b"\r\n--line--\r\n"

    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone:
            refused = await someone.upload_raw(trickle(), MULTIPART)
            assert refused.status_code == 408
        assert not world.fly.calls.count("fork")

    play(story)


def test_only_a_few_uploads_are_read_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes, "MAX_READS_AT_ONCE", 2)
    reading, go_on = 0, asyncio.Event()
    read = routes.read_upload

    async def slow(request: Request, body: AsyncGenerator[bytes]) -> Upload | Problem:
        nonlocal reading
        reading += 1
        await go_on.wait()
        return await read(request, body)

    monkeypatch.setattr(routes, "read_upload", slow)

    async def story(world: World, base: str) -> None:
        async with visitor(base) as a, visitor(base) as b, visitor(base) as c:
            held = [asyncio.create_task(one.upload(b"")) for one in (a, b)]
            await eventually(lambda: reading == 2)
            refused = await c.upload(TEXT)
            assert refused.status_code == 503
            assert "Too many uploads" in refused.text
            assert reading == 2
            go_on.set()
            assert [answer.status_code for answer in await asyncio.gather(*held)] == [422, 422]
            # A refused file gives its turn back, and the sample never needed one.
            assert (await c.upload(TEXT)).status_code == 303
        assert world.fly.calls.count("fork") == 1

    play(story)


@pytest.mark.parametrize(
    "names",
    [
        {"people": "\n".join(f"Name {number}" for number in range(11))},
        {"people": "\n".join("abcdef"), "companies": "\n".join("ghijkl")},
        {"people": "x" * 101},
        {"companies": "x"},
        {"companies": "***"},
    ],
)
def test_names_to_hide_are_limited(names: dict[str, str]) -> None:
    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone:
            refused = await someone.upload(TEXT, **names)
            assert refused.status_code == 422
            assert "check the names" in refused.text
        assert not world.fly.calls.count("fork")

    play(story)


def test_uploads_and_the_sample_share_their_places() -> None:
    async def story(world: World, base: str) -> None:
        async with visitor(base) as one, visitor(base) as two:
            await one.press()
            first = await one.review()
            refused = await two.upload(TEXT)
            assert refused.status_code == 503
            assert "Someone else is trying it" in refused.text
            # One trial per person: this leads back to the review they have.
            assert (await one.upload(TEXT)).headers["location"] == "/demo"
            assert await one.review() == first

            world.vaults[0].end(SessionStatus.REJECTED)
            await eventually(lambda: not world.fly.records, seconds=10)
            await eventually_starts(two.upload)
            await two.review()
            assert "Someone else is trying it" in (await one.press()).text
        assert world.fly.calls.count("fork") == 2

    play(story)


async def eventually_starts(start: Callable[[], Awaitable[httpx2.Response]]) -> None:
    async with asyncio.timeout(5):
        while (await start()).status_code != 303:  # noqa: ASYNC110 - it asks a page
            await asyncio.sleep(0.05)


def test_simultaneous_uploads_cannot_pass_the_limit() -> None:
    async def story(world: World, base: str) -> None:
        async with visitor(base) as a, visitor(base) as b, visitor(base) as c, visitor(base) as d:
            answers = await asyncio.gather(*(one.upload(TEXT) for one in (a, b, c, d)))
            assert sorted(answer.status_code for answer in answers) == [303, 503, 503, 503]
        assert world.fly.calls.count("fork") == 1

    play(story)


def test_a_double_click_uploads_once() -> None:
    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone:
            answers = await asyncio.gather(someone.upload(TEXT), someone.upload(TEXT))
            assert [answer.status_code for answer in answers] == [303, 303]
            await someone.review()
        assert world.fly.calls.count("fork") == 1

    play(story)


def test_uploads_and_the_sample_share_the_limit_per_address() -> None:
    async def story(world: World, base: str) -> None:
        world.source.document = None  # so that every start of the sample fails at once
        async with visitor(base) as someone:
            for _ in range(3):
                assert (await someone.press()).status_code == 303
                await opened(someone.get)
            # Refused files count too.
            for _ in range(2):
                assert (await someone.upload(b"")).status_code == 422
            for refused in (await someone.upload(TEXT), await someone.press()):
                assert refused.status_code == 429
                assert refused.headers["retry-after"] == "60"

    play(story)


def test_only_the_page_itself_can_upload() -> None:
    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone:
            for site in ("cross-site", "same-site", "none", ""):
                assert (await someone.upload(TEXT, site=site)).status_code == 403
            someone.cookies.clear()
            refused = await someone.upload(TEXT)
            assert refused.status_code == 400
            assert "no cookie" in refused.text
        assert not world.fly.calls.count("fork")

    play(story)


def test_a_visitor_cannot_reach_an_upload_of_another(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROKER_DEMO_MAX_SESSIONS", "2")

    async def story(world: World, base: str) -> None:
        async with visitor(base) as one, visitor(base) as two:
            await one.upload(TEXT)
            address = await one.review()
            await two.upload(b"Something else.")
            assert await two.review() != address
            receipt = address.replace("sessions", "receipts")
            await sent_to_login(two, address)
            await sent_to_login(two, receipt)
            for vault in world.vaults:
                vault.end(SessionStatus.REJECTED)
            await eventually(lambda: not world.fly.records, seconds=10)
            assert (await one.get(receipt)).status_code == 200
            await sent_to_login(two, receipt)

    play(story)


def test_an_employee_can_upload_and_keeps_their_login() -> None:
    async def story(world: World, base: str) -> None:
        async with browser(base, ALICE) as alice:
            sent = await alice.post("/demo/upload", files={"document": ("note.txt", TEXT)})
            assert sent.headers["location"] == "/demo"
            assert "set-cookie" not in sent.headers
            review = await opened(alice.get)
            assert (await alice.get(review.headers["location"])).status_code == 200
        assert world.vaults[0].ingested
        assert world.vaults[0].ingested.employee_id == ALICE

    play(story)


@pytest.mark.parametrize("path", ["/ingest", None], ids=["the vault refuses", "no vault"])
def test_a_failed_upload_leaves_nothing(caplog: pytest.LogCaptureFixture, path: str | None) -> None:
    caplog.set_level(logging.DEBUG)

    async def story(world: World, base: str) -> None:
        route = world.network.fault
        assert route

        async def fail(sent: httpx2.Request) -> httpx2.Response | None:
            if sent.url.path == path:
                return httpx2.Response(500, content=TEXT)
            return await route(sent)

        async def refuse_forks(
            operation: str, _: httpx2.Request, response: httpx2.Response
        ) -> httpx2.Response:
            return httpx2.Response(500) if operation == "fork" else response

        world.network.fault = fail
        async with visitor(base) as someone:
            if path is None:
                world.fly.hook = refuse_forks
            await someone.upload(TEXT, people="Mara Quill")
            page = await opened(someone.get)
            assert page.status_code == 503
            assert "Your text could not be opened" in page.text
            assert "Mara" not in page.text
            await eventually(lambda: not world.fly.records, seconds=10)

            world.network.fault = route
            world.fly.hook = None
            await eventually_starts(someone.upload)
            await someone.review()

    play(story)
    assert_silent(caplog)


class Watched(bytes):
    """Counts how many are still held somewhere, because bytes take no weak reference."""

    held = 0

    def __new__(cls, content: bytes) -> "Watched":
        cls.held += 1
        return super().__new__(cls, content)

    def __del__(self) -> None:
        type(self).held -= 1


@pytest.mark.parametrize("works", [True, False])
def test_the_text_is_let_go_once_the_vault_has_it_or_the_start_failed(
    monkeypatch: pytest.MonkeyPatch, works: bool
) -> None:
    async def read(_request: Request, _body: AsyncGenerator[bytes]) -> Upload:
        return Upload(Watched(TEXT))

    monkeypatch.setattr(routes, "read_upload", read)

    async def story(world: World, base: str) -> None:
        reached, go_on = asyncio.Event(), asyncio.Event()

        async def hold(
            operation: str, _: httpx2.Request, response: httpx2.Response
        ) -> httpx2.Response:
            if operation == "fork":
                reached.set()
                await go_on.wait()
            return response

        world.fly.hook = hold
        route = world.network.fault
        assert route

        async def maybe_fail(sent: httpx2.Request) -> httpx2.Response | None:
            if sent.url.path == "/ingest" and not works:
                return httpx2.Response(500)
            return await route(sent)

        world.network.fault = maybe_fail
        async with visitor(base) as someone:
            await someone.upload()
            await reached.wait()
            gc.collect()
            assert Watched.held == 1
            go_on.set()
            assert (await opened(someone.get)).status_code == (303 if works else 503)
            gc.collect()
            assert Watched.held == 0

    play(story)


def test_stopping_the_broker_removes_the_vault_of_an_upload() -> None:
    async def story(world: World, base: str) -> None:
        async with visitor(base) as someone:
            await someone.upload(TEXT)
            await someone.review()
            assert world.fly.records

    assert not play(story).fly.records


def test_an_ai_tool_cannot_send_a_document() -> None:
    async def story(world: World, base: str) -> None:
        async with ai(base, ALICE) as tool:
            listed = (await tool.list_tools()).tools
            assert {t.name: set(t.input_schema["properties"]) for t in listed} == {
                "request_document": {"description", "task"},
                "get_approved_context": {"session_id"},
                "submit_answer": {"session_id", "answer"},
            }
        assert not world.vaults

    play(story)


def test_the_example_answer_names_a_few_placeholders_and_quotes_nothing() -> None:
    text = (
        "Zebra [SECRET_1] [PERSON_2] [PERSON_2] [AMOUNT_10] [Person 3] [PERSON_0] [OTHER_1] "
        "[company_1] [COMPANY_1] [EMAIL_1] [PHONE_1] [PERSON_4] "
    )
    answer = trials.example_answer(text)
    listed = [line for line in answer.splitlines() if line.startswith("- ")]
    assert listed == [
        "- Person: [PERSON_2]",
        "- Amount: [AMOUNT_10]",
        "- Company: [COMPANY_1]",
        "- Email address: [EMAIL_1]",
        "- Phone number: [PHONE_1]",
    ]
    assert "Zebra" not in answer


@pytest.mark.parametrize(
    "text", ["", "Zebra crossing.", "[SECRET_1]", f"[PERSON_{'1' * 300_000}] Zebra"]
)
def test_the_example_answer_works_without_placeholders(text: str) -> None:
    answer = trials.example_answer(text)
    assert "nothing to put back" in answer
    assert "[" not in answer
    assert "Zebra" not in answer
    AnswerRequest(answer=answer)
