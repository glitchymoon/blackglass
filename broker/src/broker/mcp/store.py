from uuid import UUID

from broker.interfaces import Session


class InMemorySessionStore:
    """The `SessionStore`. A restart forgets every session, and destroys every vault."""

    def __init__(self) -> None:
        self._sessions: dict[UUID, Session] = {}

    async def add(self, session: Session) -> None:
        self._sessions[session.session_id] = session

    async def get(self, session_id: UUID) -> Session | None:
        return self._sessions.get(session_id)

    async def list_all(self) -> list[Session]:
        return list(self._sessions.values())

    async def remove(self, session_id: UUID) -> None:
        self._sessions.pop(session_id, None)
