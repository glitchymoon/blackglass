from uuid import uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from broker.interfaces import Session
from contracts import TICKET_ALGORITHM, TicketClaims


class Ed25519TicketSigner:
    """Satisfies `TicketSigner`. The app needs exactly one: its key exists only in memory."""

    def __init__(self) -> None:
        self._key = Ed25519PrivateKey.generate()

    @property
    def public_key_pem(self) -> str:
        public_key = self._key.public_key()
        return public_key.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()

    def sign(self, session: Session) -> str:
        claims = TicketClaims.issue(
            session_id=session.session_id, employee_id=session.employee_id, jti=uuid4()
        )
        return jwt.encode(claims.model_dump(mode="json"), self._key, algorithm=TICKET_ALGORITHM)
