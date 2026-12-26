"""Seams between the parts of the broker, so each part can be built and tested alone."""

from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True)
class SourceDocument:
    """A fetched file. The broker passes the bytes on and never decodes them."""

    name: str
    content: bytes = field(repr=False)


class DocumentSource(Protocol):
    async def fetch(self, description: str) -> SourceDocument | None:
        """Return the one file that matches, or None if there is no single clear match."""
        ...


@dataclass(frozen=True)
class VaultAccess:
    """How to reach one vault. The token is the broker's own and is never shown to a browser."""

    base_url: str
    token: str = field(repr=False)


class VaultManager(Protocol):
    async def create(self, session_id: UUID) -> VaultAccess:
        """Start a sealed vault that is ready for `/ingest`."""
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

    async def remove(self, session_id: UUID) -> None: ...
