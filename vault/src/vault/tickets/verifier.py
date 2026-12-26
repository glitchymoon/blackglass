from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Final
from uuid import UUID

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from jwt import PyJWS

from contracts import TICKET_ALGORITHM, IngestRequest, TicketClaims
from vault.interfaces import TicketVerifier

# How far the broker's clock and the vault's may be apart.
_CLOCK_DIFFERENCE: Final = timedelta(seconds=5)
# A real ticket is about 400 characters. Anyone can post to `/enter`.
_MAX_TICKET_LENGTH: Final = 4096
# Each entry is remembered until the vault is gone. One employee needs a few in 30 minutes.
_MAX_ENTRIES: Final = 200


def _load_key(pem: str) -> Ed25519PublicKey:
    try:
        key = load_pem_public_key(pem.encode())
    except (ValueError, UnsupportedAlgorithm):
        key = None
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("the ticket key is not a PEM Ed25519 public key")
    return key


class _Ed25519TicketVerifier:
    def __init__(self, session_id: UUID, employee_id: str, key: Ed25519PublicKey) -> None:
        self._session_id = session_id
        self._employee_id = employee_id
        self._key = key
        self._used: set[UUID] = set()
        self._lock = Lock()

    def accept(self, ticket: str) -> bool:
        try:
            claims = self._read(ticket)
        except Exception:
            # Broad because the ticket is hostile input and an error could end up in a log.
            return False
        now = datetime.now(UTC)
        if (
            claims.session_id != self._session_id
            or claims.employee_id != self._employee_id
            or claims.iat > now + _CLOCK_DIFFERENCE
            or claims.exp <= now - _CLOCK_DIFFERENCE
        ):
            return False
        with self._lock:
            if claims.jti in self._used or len(self._used) >= _MAX_ENTRIES:
                return False
            self._used.add(claims.jti)
            return True

    def _read(self, ticket: str) -> TicketClaims:
        """Return the claims of a correctly signed ticket, or raise."""
        if len(ticket) > _MAX_TICKET_LENGTH:
            raise ValueError("ticket is too long")
        # The signature only. `jwt.decode` would also judge the times, but it reads some numbers
        # differently from `TicketClaims`, which limits the lifetime.
        payload = PyJWS().decode(ticket, self._key, algorithms=[TICKET_ALGORITHM])
        return TicketClaims.model_validate_json(payload)


def create_ticket_verifier(request: IngestRequest) -> TicketVerifier:
    """Satisfies `TicketVerifierFactory`. Keeps the IDs and the key, and not the request."""
    return _Ed25519TicketVerifier(
        request.session_id, request.employee_id, _load_key(request.ticket_public_key)
    )
