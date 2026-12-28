"""Small stand-ins for the parts the gate is given, and a vault built from them."""

import asyncio
import json
import re
import time
from collections.abc import Callable, Collection, Generator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from threading import Event
from uuid import UUID

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from tests.fakes import samples
from tests.fakes.broker import FakeBroker
from tests.fakes.vault import contains_name

from contracts import (
    PLACEHOLDER_PATTERN,
    TICKET_ALGORITHM,
    CompanyTerm,
    IngestRequest,
    SessionStatus,
    TicketClaims,
    ValueKind,
)
from vault.errors import register_error_handlers
from vault.interfaces import (
    AnswerPage,
    ClueReport,
    DrillResult,
    Engine,
    Finding,
    HiddenValue,
    Leak,
    MaskedDocument,
    NameReport,
    Reason,
    RestoredAnswer,
    ReviewPage,
)
from vault.session import SessionSettings, create_gate

TOKEN = "fake-broker-token-of-32-characters"  # noqa: S105
BROKER = {"Authorization": f"Bearer {TOKEN}"}
CLUE = "the only children's hospital in Leeds"

HIDDEN = {
    "[COMPANY_1]": HiddenValue("Acme Corp", ValueKind.COMPANY, Reason.COMPANY_LIST),
    "[COMPANY_2]": HiddenValue("Northwind Partners", ValueKind.COMPANY, Reason.COMPANY_LIST),
    "[PERSON_1]": HiddenValue("John Smith", ValueKind.PERSON, Reason.COMPANY_LIST),
    "[AMOUNT_1]": HiddenValue("$2,000,000", ValueKind.AMOUNT, Reason.AMOUNT),
    "[AMOUNT_2]": HiddenValue("$1,000,000", ValueKind.AMOUNT, Reason.AMOUNT),
    "[AMOUNT_3]": HiddenValue("$50,000", ValueKind.AMOUNT, Reason.AMOUNT),
    "[EMAIL_1]": HiddenValue("john.smith@acme.example", ValueKind.EMAIL, Reason.EMAIL),
    "[PHONE_1]": HiddenValue("+44 113 496 0123", ValueKind.PHONE, Reason.PHONE),
    "[SECRET_1]": HiddenValue("sample-winter-lamp", ValueKind.SECRET, Reason.SECRET),
}


FOUND = (CompanyTerm(value="Found Name", kind=ValueKind.PERSON),)


class StandInNameFinder:
    def __init__(self) -> None:
        self.used_model = True

    def find_names(self, text: str) -> NameReport:
        return NameReport(FOUND, self.used_model)


class DemoEngine:
    """Knows the demo contract only."""

    def mask(
        self,
        text: str,
        terms: Sequence[CompanyTerm],
        found: Sequence[CompanyTerm] = (),
        by_model: Collection[str] = (),
    ) -> MaskedDocument:
        assert found == FOUND
        assert text == samples.read("contract.txt"), "use the demo contract"
        assert terms == samples.company_terms()
        return MaskedDocument(samples.read("masked.txt"), HIDDEN)

    def find_leaks(
        self, text: str, masked: MaskedDocument, terms: Sequence[CompanyTerm]
    ) -> list[Leak]:
        assert terms == samples.company_terms()
        return [
            Leak(max(text.find(value.original), 0), len(text), value.reason, value.kind)
            for value in masked.hidden.values()
            if contains_name(text, value.original)
            or (value.kind is ValueKind.SECRET and value.original in text)
        ]

    def restore(self, answer: str, masked: MaskedDocument, approved_text: str) -> RestoredAnswer:
        def original(match: re.Match[str]) -> str:
            value = masked.hidden[match[0]]
            shown = match[0] in approved_text and value.kind is not ValueKind.SECRET
            return value.original if shown else match[0]

        return RestoredAnswer(PLACEHOLDER_PATTERN.sub(original, answer), warnings=())


@dataclass
class Pause:
    """Holds a slow part in place until the test has done something else."""

    reached: Event = field(default_factory=Event)
    resume: Event = field(default_factory=Event)

    def __call__(self) -> None:
        self.reached.set()
        assert self.resume.wait(5), "the test never resumed this, or it blocked the event loop"


class HookedEngine(DemoEngine):
    """Runs a hook before a method, to pause it or make it fail."""

    def __init__(self) -> None:
        self.before: dict[str, Callable[[], None]] = {}

    def _run_hook(self, method: str) -> None:
        self.before.get(method, lambda: None)()

    def mask(
        self,
        text: str,
        terms: Sequence[CompanyTerm],
        found: Sequence[CompanyTerm] = (),
        by_model: Collection[str] = (),
    ) -> MaskedDocument:
        self._run_hook("mask")
        return super().mask(text, terms, found, by_model)

    def find_leaks(
        self, text: str, masked: MaskedDocument, terms: Sequence[CompanyTerm]
    ) -> list[Leak]:
        self._run_hook("find_leaks")
        return super().find_leaks(text, masked, terms)

    def restore(self, answer: str, masked: MaskedDocument, approved_text: str) -> RestoredAnswer:
        self._run_hook("restore")
        return super().restore(answer, masked, approved_text)


class StandInClueFinder:
    def __init__(self) -> None:
        self.never_returns = False
        self.started = Event()
        self.stopped = Event()

    async def find_clues(self, masked_text: str) -> ClueReport:
        self.started.set()
        try:
            if self.never_returns:
                await asyncio.Event().wait()
        finally:
            self.stopped.set()
        start = masked_text.index(CLUE)
        return ClueReport([Finding(start, start + len(CLUE), Reason.ONLY_ONE)], used_model=True)


class StandInRenderer:
    """Renders what it was given as JSON, so that tests can read every value back."""

    def __init__(self) -> None:
        self.before: Callable[[], None] = lambda: None

    def waiting(self, status: SessionStatus, csrf: str) -> str:
        return self._render("waiting", {"status": status, "csrf": csrf})

    def review(self, page: ReviewPage) -> str:
        return self._render("review", asdict(page))

    def answer(self, page: AnswerPage) -> str:
        return self._render("answer", asdict(page))

    def final(self, status: SessionStatus) -> str:
        return self._render("final", {"status": status})

    def _render(self, name: str, values: dict[str, object]) -> str:
        self.before()
        return json.dumps({"page": name, **values})


class StandInDrill:
    def __init__(self) -> None:
        self.blocked = True
        self.during: Callable[[], None] = lambda: None

    async def run(self) -> DrillResult:
        self.during()
        return DrillResult(blocked=self.blocked)


class StandInVerifier:
    def __init__(self, request: IngestRequest) -> None:
        key = load_pem_public_key(request.ticket_public_key.encode())
        if not isinstance(key, Ed25519PublicKey):
            raise ValueError("not an Ed25519 key")
        self._key = key
        self._request = request
        self._used: set[UUID] = set()

    def accept(self, ticket: str) -> bool:
        try:
            claims = TicketClaims.model_validate(
                jwt.decode(ticket, self._key, algorithms=[TICKET_ALGORITHM])
            )
        except (jwt.InvalidTokenError, ValidationError):
            return False
        expected = (self._request.session_id, self._request.employee_id)
        if (claims.session_id, claims.employee_id) != expected or claims.jti in self._used:
            return False
        # Long enough for a second copy to get this far, if the gate ever ran these in threads.
        time.sleep(0.01)
        self._used.add(claims.jti)
        return True


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def create_vault_app(
    *,
    token: str = TOKEN,
    clock: Callable[[], datetime],
    engine: Engine,
    name_finder: StandInNameFinder | None = None,
    clue_finder: StandInClueFinder | None = None,
    renderer: StandInRenderer | None = None,
    drill: StandInDrill | None = None,
) -> FastAPI:
    gate = create_gate(
        settings=SessionSettings(broker_token=SecretStr(token)),
        engine=engine,
        name_finder=name_finder or StandInNameFinder(),
        clue_finder=clue_finder or StandInClueFinder(),
        renderer=renderer or StandInRenderer(),
        drill=drill or StandInDrill(),
        ticket_verifier=StandInVerifier,
        clock=clock,
    )
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(gate.router)
    app.add_middleware(gate.middleware)
    return app


@contextmanager
def open_client(app: FastAPI) -> Generator[TestClient]:
    # HTTPS, or the client would not send back a `Secure` cookie.
    with TestClient(app, base_url="https://vault.example", follow_redirects=False) as client:
        yield client


def ticket_form(broker: FakeBroker) -> dict[str, str]:
    return {"ticket": broker.sign(broker.claims())}


class Employee:
    """A browser that has entered the vault."""

    def __init__(self, client: TestClient, broker: FakeBroker) -> None:
        self._client = client
        response = client.post("/enter", data=ticket_form(broker))
        assert response.status_code == 303, response.text
        # A final page carries no token.
        self.csrf = str(self.page().get("csrf", ""))

    def page(self) -> dict[str, object]:
        response = self._client.get("/review")
        assert response.status_code == 200
        return response.json()

    def post(self, action: str, **fields: str) -> tuple[int, str]:
        response = self._client.post(f"/review/{action}", data={"csrf": self.csrf, **fields})
        return response.status_code, response.text
