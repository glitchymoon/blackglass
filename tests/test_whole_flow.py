"""The product from end to end: the real broker, and a real vault in its own process."""

import asyncio
import json
import os
import ssl
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from html.parser import HTMLParser
from pathlib import Path

import httpx2
import pytest

import demo
from broker.app import create_app
from broker.demo.trials import LABEL, UPLOAD_LABEL
from tests.broker.demo.test_demo import visitor
from tests.broker.login.standins import ALICE, PASSWORDS, TOKENS, employees, ticket_in
from tests.broker.mcp.harness import call, eventually, serve
from tests.broker.test_whole_broker import ai, browser
from tests.fakes import samples


class Form(HTMLParser):
    """The CSRF token and the text box of a page, and all its text."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.csrf = self.text = self.all_text = ""
        self._in_box = False
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        self._in_box = tag == "textarea"
        if values.get("name") == "csrf":
            self.csrf = values.get("value") or ""

    def handle_endtag(self, tag: str) -> None:
        self._in_box = False

    def handle_data(self, data: str) -> None:
        self.all_text += data
        if self._in_box:
            self.text += data


@pytest.fixture
def sprites(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> demo.LocalSprites:
    monkeypatch.setenv("SSL_CERT_FILE", "")  # so that it is put back afterwards
    # A port nobody listens on: this test must not depend on a model.
    monkeypatch.setenv("VAULT_CLUE_PORT", "1")
    listed = json.dumps([employee.model_dump() for employee in employees()])
    monkeypatch.setenv("BROKER_LOGIN_EMPLOYEES", listed)
    monkeypatch.setenv("BROKER_RECEIPTS_PATH", str(tmp_path / "receipts.sqlite"))
    monkeypatch.setenv("BROKER_MCP_PUBLIC_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("BROKER_MCP_COMPANY_TERMS_FILE", str(samples.DEMO / "company_terms.json"))
    return demo.LocalSprites(*demo.make_certificate(tmp_path))


@asynccontextmanager
async def vault_browser(address: str, ticket: str) -> AsyncGenerator[httpx2.AsyncClient]:
    trust = ssl.create_default_context(cafile=os.environ["SSL_CERT_FILE"])
    async with httpx2.AsyncClient(base_url=address, verify=trust, trust_env=False) as client:
        assert (await client.post("/enter", data={"ticket": ticket})).status_code == 303
        assert (await client.post("/enter", data={"ticket": ticket})).status_code == 403
        yield client


def test_the_ai_sees_only_what_the_employee_approved(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sprites: demo.LocalSprites
) -> None:
    async def run() -> None:
        services, sprites = demo.local_services(tmp_path, demo.find_files(None))
        app = create_app(services)
        async with asyncio.timeout(50), serve(app) as base, ai(base, ALICE) as tool:
            link = await call(
                tool, "request_document", description="the Acme contract", task="List the risks."
            )
            session_id = link["session_id"]
            [vault] = sprites.vaults.values()

            async with browser(base, ALICE) as broker_page:
                ticket = ticket_in((await broker_page.get(f"/sessions/{session_id}")).text)
                async with vault_browser(f"https://127.0.0.1:{vault.port}", ticket) as page:

                    async def form() -> Form:
                        return Form((await page.get("/review")).text)

                    async with asyncio.timeout(20):
                        while not (review := await form()).text:  # noqa: ASYNC110 - it polls a page
                            await asyncio.sleep(0.05)
                    assert review.text.strip() == samples.read("masked.txt").strip()
                    assert "List the risks." in review.all_text

                    async def post(action: str, **fields: str) -> httpx2.Response:
                        data = {"csrf": (await form()).csrf, **fields}
                        return await page.post(f"/review/{action}", data=data)

                    leak = await post("approve", text="Acme Corp owes $2,000,000.")
                    assert leak.status_code == 422
                    approved = samples.read("approved.txt")
                    assert (await post("approve", text=approved)).status_code == 303

                    context = await call(tool, "get_approved_context", session_id=session_id)
                    assert context == {"status": "approved", "text": approved}
                    answer = samples.read("answer.txt")
                    await call(tool, "submit_answer", session_id=session_id, answer=answer)

                    shown = " ".join((await form()).all_text.split())
                    assert " ".join(samples.read("restored.txt").split()) in shown
                    assert (await post("finish")).status_code == 200

                await eventually(lambda: not sprites.vaults, seconds=25)
                assert vault.process
                assert vault.process.poll() is not None
                receipt = await broker_page.get(f"/receipts/{session_id}")
                assert receipt.status_code == 200
                assert "Acme" not in receipt.text

    assert PASSWORDS
    assert TOKENS
    asyncio.run(run())


def test_a_visitor_tries_the_demo_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sprites: demo.LocalSprites
) -> None:
    monkeypatch.setenv("BROKER_DEMO_ENABLED", "true")
    monkeypatch.setenv("BROKER_DEMO_ANSWER_FILE", str(samples.DEMO / "answer.txt"))

    async def run() -> None:
        services, sprites = demo.local_services(tmp_path, demo.find_files(None))
        async with (
            asyncio.timeout(60),
            serve(create_app(services)) as base,
            visitor(base) as someone,
        ):
            assert (await someone.press()).status_code == 303
            address = await someone.review()
            [vault] = sprites.vaults.values()
            ticket = ticket_in((await someone.get(address)).text)
            async with vault_browser(f"https://127.0.0.1:{vault.port}", ticket) as page:

                async def form() -> Form:
                    return Form((await page.get("/review")).text)

                while not (review := await form()).text:  # noqa: ASYNC110 - it polls a page
                    await asyncio.sleep(0.05)
                assert review.text.strip() == samples.read("masked.txt").strip()

                data = {"csrf": review.csrf, "text": samples.read("approved.txt")}
                assert (await page.post("/review/approve", data=data)).status_code == 303
                answered = await form()
                while LABEL not in answered.all_text:
                    await asyncio.sleep(0.05)
                    answered = await form()
                shown = " ".join(answered.all_text.split())
                assert " ".join(samples.read("restored.txt").split()) in shown
                finished = await page.post("/review/finish", data={"csrf": answered.csrf})
                assert finished.status_code == 200

            await eventually(lambda: not sprites.vaults, seconds=25)
            receipt = await someone.get(address.replace("sessions", "receipts"))
            assert receipt.status_code == 200
            assert "Finished" in receipt.text
            assert "Acme" not in receipt.text

    asyncio.run(run())


def test_a_visitor_tries_the_demo_page_with_their_own_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sprites: demo.LocalSprites
) -> None:
    monkeypatch.setenv("BROKER_DEMO_ENABLED", "true")
    monkeypatch.setenv("BROKER_DEMO_UPLOAD_ENABLED", "true")
    monkeypatch.setenv("BROKER_DEMO_ANSWER_FILE", str(samples.DEMO / "answer.txt"))
    text = b"Mara Quill of Fable Works owes $4,321.\nMara Quill pays in May.\n"

    async def run() -> None:
        services, sprites = demo.local_services(tmp_path, {})
        async with (
            asyncio.timeout(60),
            serve(create_app(services)) as base,
            visitor(base) as someone,
        ):
            sent = await someone.upload(text, people="Mara Quill", companies="Fable Works")
            assert sent.status_code == 303
            address = await someone.review()
            [vault] = sprites.vaults.values()
            ticket = ticket_in((await someone.get(address)).text)
            async with vault_browser(f"https://127.0.0.1:{vault.port}", ticket) as page:

                async def form() -> Form:
                    return Form((await page.get("/review")).text)

                while not (review := await form()).text:  # noqa: ASYNC110 - it polls a page
                    await asyncio.sleep(0.05)
                masked = "[PERSON_1] of [COMPANY_1] owes [AMOUNT_1].\n[PERSON_1] pays in May."
                assert review.text.strip() == masked

                data = {"csrf": review.csrf, "text": masked}
                assert (await page.post("/review/approve", data=data)).status_code == 303
                answered = await form()
                while UPLOAD_LABEL not in answered.all_text:
                    await asyncio.sleep(0.05)
                    answered = await form()
                for line in ("Person: Mara Quill", "Company: Fable Works", "Amount: $4,321"):
                    assert f"- {line}" in answered.all_text
                finished = await page.post("/review/finish", data={"csrf": answered.csrf})
                assert finished.status_code == 200

            await eventually(lambda: not sprites.vaults, seconds=25)
            assert vault.process
            assert vault.process.poll() is not None
            receipt = await someone.get(address.replace("sessions", "receipts"))
            assert "Finished" in receipt.text
            for hidden in ("Mara", "Fable", "4,321"):
                assert hidden not in receipt.text

    asyncio.run(run())
