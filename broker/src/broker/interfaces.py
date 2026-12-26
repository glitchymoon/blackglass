"""Seams between the parts of the broker, so each part can be built and tested alone."""

from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from fastapi import Request

from contracts import AnswerRequest, IngestRequest, Receipt, ReleaseResponse


@dataclass(frozen=True)
class SourceDocument:
    """A fetched file. The broker passes the bytes on and never decodes them."""

    name: str
    content: bytes = field(repr=False)


class DocumentSource(Protocol):
    async def fetch(self, employee_id: str, description: str) -> SourceDocument | None:
        """Return the one clear match among files this employee may read, or None."""
        ...


@dataclass(frozen=True)
class VaultAccess:
    """How to reach one vault. The token is the broker's own and is never shown to a browser."""

    base_url: str
    token: str = field(repr=False)


class VaultManager(Protocol):
    async def create(self, session_id: UUID) -> VaultAccess:
        """Start a sealed vault that is ready for `/ingest`. The caller then adds the session."""
        ...

    async def destroy(self, session_id: UUID) -> None:
        """Safe to call twice, and for a vault that never started."""
        ...


@dataclass(frozen=True)
class Session:
    session_id: UUID
    employee_id: str
    vault: VaultAccess


class SessionStore(Protocol):
    async def add(self, session: Session) -> None: ...

    async def get(self, session_id: UUID) -> Session | None: ...

    async def list_all(self) -> list[Session]: ...

    async def remove(self, session_id: UUID) -> None: ...


class VaultConflictError(Exception):
    """The vault answered `409`: the call does not fit the session's status."""


class VaultUnavailableError(Exception):
    """The vault could not be reached, or gave any other unexpected answer."""


class VaultClient(Protocol):
    """Every call raises VaultConflictError or VaultUnavailableError, and nothing else."""

    async def ingest(self, vault: VaultAccess, request: IngestRequest) -> None: ...

    async def release(self, vault: VaultAccess) -> ReleaseResponse: ...

    async def submit_answer(self, vault: VaultAccess, request: AnswerRequest) -> None: ...

    async def receipt(self, vault: VaultAccess) -> Receipt: ...


class ReceiptStore(Protocol):
    async def save(self, receipt: Receipt) -> None:
        """Safe to call twice for one session; the later receipt wins."""
        ...

    async def get(self, session_id: UUID) -> Receipt | None: ...


class EmployeeLogin(Protocol):
    async def require(self, request: Request) -> str:
        """Return the employee ID, or raise an HTTPException that leads to the login page."""
        ...

    def employee_for_mcp_token(self, token: str) -> str | None:
        """Return the same employee ID that `require` gives for that person."""
        ...


class TicketSigner(Protocol):
    @property
    def public_key_pem(self) -> str:
        """Goes into every `IngestRequest`. The private key never leaves the signer."""
        ...

    def sign(self, session: Session) -> str: ...
