import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID

import httpx2
from pydantic import SecretStr

from broker.interfaces import Session, VaultAccess, VaultUnavailableError
from broker.vaults import SpriteVaultManager, VaultSettings, VaultWatcher
from contracts import AnswerRequest, IngestRequest, Receipt, ReleaseResponse, SessionStatus

SID = UUID("01234567-89ab-4def-8000-0123456789ab")
OTHER = UUID("fedcba98-7654-4321-8000-fedcba987654")
NAME = "bg-v-s-0123456789ab4def"
OTHER_NAME = "bg-v-s-fedcba9876544321"
FLY_AUTH = "sample-fly-credential"
VAULT_AUTH = "sample-vault-credential"
ORIGIN = f"https://http--{NAME}--default--demo.sprites.app"
BODY = "sample-response-details"
ROOT = "/v1/sprites"


class Clock:
    def __init__(self) -> None:
        self.elapsed = 0.0
        self.epoch = 1_800_000_000.0

    def time(self) -> float:
        return self.epoch + self.elapsed

    def monotonic(self) -> float:
        return self.elapsed

    def advance(self, seconds: float) -> None:
        self.elapsed += seconds

    async def sleep(self, seconds: float, /) -> None:
        self.advance(seconds)
        await asyncio.sleep(0)


type Hook = Callable[[str, httpx2.Request, httpx2.Response], Awaitable[httpx2.Response]]


class FakeSprites:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.records: dict[str, str] = {}
        self.requests: list[tuple[str, httpx2.Request]] = []
        self.hook: Hook | None = None
        self.page_size = 100
        self.never_ready = False
        self.ready_after = 0
        self.public_url = ORIGIN + "/"
        self.list_down = False
        self.failed_deletes = 0
        self.delayed_deletes = 0
        self.events: list[str] = []

    def add(self, name: str, age: float = 0) -> None:
        self.records[name] = datetime.fromtimestamp(self.clock.time() - age, UTC).isoformat()

    def manager(self) -> SpriteVaultManager:
        settings = VaultSettings(
            fly_token=SecretStr(FLY_AUTH), service_argv=("/app/serve-vault", "--port", "8080")
        )
        return SpriteVaultManager(
            settings, clock=self.clock, transport=httpx2.MockTransport(self.handle)
        )

    @property
    def calls(self) -> list[str]:
        return [operation for operation, _ in self.requests]

    @property
    def deleted(self) -> list[str]:
        return [
            request.url.path.rsplit("/", 1)[1] for op, request in self.requests if op == "delete"
        ]

    async def handle(self, request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "api.sprites.dev"
        assert request.headers["authorization"] == f"Bearer {FLY_AUTH}"
        assert request.headers["sprites-api-version"] == "2026-12-01"
        operation, response = self._respond(request)
        self.requests.append((operation, request))
        if self.hook is not None:
            return await self.hook(operation, request, response)
        return response

    def _respond(self, request: httpx2.Request) -> tuple[str, httpx2.Response]:
        path = request.url.path
        method = request.method
        if path == ROOT and method == "GET":
            return "list", self._page(request)
        if path == f"{ROOT}/bg-v-template/fork" and method == "POST":
            name = str(json.loads(request.content)["new_sprite_name"])
            self.add(name)
            return "fork", httpx2.Response(200, content=b'{"type":"progress"}\n{"type":"fork"}\n')
        name, _, route = path.removeprefix(f"{ROOT}/").partition("/")
        if route == "policy/network" and method == "GET":
            return "rules", httpx2.Response(
                200, json={"rules": [{"domain": "*", "action": "deny"}]}
            )
        if route == "services/http" and method == "PUT":
            return "install", httpx2.Response(200, content=b'{"type":"sprite"}\n')
        if route == "start" and method == "POST":
            return "start", httpx2.Response(
                200, content=b'{"type":"sprite_status"}\n{"type":"vm"}\n'
            )
        if route == "services/http" and method == "GET":
            ready = self.ready_after <= 0 and not self.never_ready
            self.ready_after -= 1
            public_url = (
                self.public_url
                if name == NAME
                else f"https://http--{name}--default--demo.sprites.app/"
            )
            return "ready", httpx2.Response(
                200, json={"data": {"public_url": public_url, "runtime": {"ready": ready}}}
            )
        if not route and method == "GET":
            if name in self.records:
                return "get", httpx2.Response(200, json={"name": name})
            return "get", httpx2.Response(404)
        if not route and method == "DELETE":
            self.events.append("delete")
            return "delete", self._delete(name)
        raise AssertionError("Unexpected Sprites API request")

    def _page(self, request: httpx2.Request) -> httpx2.Response:
        assert request.url.params["prefix"] == "bg-v-s-"
        if self.list_down:
            return httpx2.Response(503, content=BODY)
        start = int(request.url.params.get("continuation_token", "0"))
        end = start + self.page_size
        more = end < len(self.records)
        return httpx2.Response(
            200,
            json={
                "sprites": [
                    {"name": name, "created_at": date}
                    for name, date in list(self.records.items())[start:end]
                ],
                "next_continuation_token": str(end) if more else None,
                "has_more": more,
            },
        )

    def _delete(self, name: str) -> httpx2.Response:
        if self.failed_deletes:
            self.failed_deletes -= 1
            return httpx2.Response(503, content=BODY)
        if name not in self.records:
            return httpx2.Response(404)
        if self.delayed_deletes:
            self.delayed_deletes -= 1
        else:
            del self.records[name]
        return httpx2.Response(204)


class Sessions:
    def __init__(self, events: list[str]) -> None:
        self.data: dict[UUID, Session] = {}
        self.events = events
        self.unavailable = False

    async def add(self, session: Session) -> None:
        self.data[session.session_id] = session

    async def get(self, session_id: UUID) -> Session | None:
        return self.data.get(session_id)

    async def list_all(self) -> list[Session]:
        if self.unavailable:
            raise RuntimeError(BODY)
        return list(self.data.values())

    async def remove(self, session_id: UUID) -> None:
        self.events.append("remove")
        self.data.pop(session_id, None)


class Receipts:
    def __init__(self, events: list[str]) -> None:
        self.data: dict[UUID, Receipt] = {}
        self.events = events
        self.unavailable = False

    async def save(self, receipt: Receipt) -> None:
        self.events.append("save")
        if self.unavailable:
            raise OSError(BODY)
        self.data[receipt.session_id] = receipt

    async def get(self, session_id: UUID) -> Receipt | None:
        return self.data.get(session_id)


class Vault:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.status = SessionStatus.PREPARING
        self.calls: list[VaultAccess] = []
        self.release_calls: list[VaultAccess] = []
        self.hang: VaultAccess | None = None
        self.hanging = asyncio.Event()
        self.polled_during_hang: list[VaultAccess] = []
        self.receipt_id = SID
        self.receipt_employee = "employee-1"
        self.receipt_unavailable = False
        self.release_unavailable = False

    async def release(self, vault: VaultAccess) -> ReleaseResponse:
        self.release_calls.append(vault)
        await self._reach(vault)
        if self.release_unavailable:
            raise VaultUnavailableError(BODY)
        text = "Approved." if self.status == SessionStatus.APPROVED else None
        return ReleaseResponse(status=self.status, text=text)

    async def receipt(self, vault: VaultAccess) -> Receipt:
        self.calls.append(vault)
        await self._reach(vault)
        if self.receipt_unavailable:
            raise VaultUnavailableError(f"{BODY} {vault.base_url} {vault.token}")
        return Receipt(
            session_id=self.receipt_id,
            employee_id=self.receipt_employee,
            status=self.status,
            hidden_values={},
            clues_flagged=0,
            approvals_blocked=0,
        )

    async def _reach(self, vault: VaultAccess) -> None:
        if self.hang == vault:
            self.hanging.set()
            first = len(self.calls)
            try:
                await asyncio.Event().wait()
            finally:
                self.polled_during_hang.extend(self.calls[first:])

    async def ingest(self, vault: VaultAccess, request: IngestRequest) -> None:
        raise AssertionError("The watcher must not ingest a document")

    async def submit_answer(self, vault: VaultAccess, request: AnswerRequest) -> None:
        raise AssertionError("The watcher must not submit an answer")


class Harness:
    def __init__(self) -> None:
        self.clock = Clock()
        self.fly = FakeSprites(self.clock)
        self.manager = self.fly.manager()
        self.sessions = Sessions(self.fly.events)
        self.receipts = Receipts(self.fly.events)
        self.vault = Vault(self.fly.events)
        self.watcher = VaultWatcher(
            self.sessions, self.vault, self.receipts, self.manager, self.clock
        )

    async def open_session(self, session_id: UUID = SID) -> VaultAccess:
        access = await self.manager.create(session_id)
        await self.sessions.add(Session(session_id, "employee-1", access))
        return access
