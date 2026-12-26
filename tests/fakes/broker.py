"""Stands in for the broker, so the vault can be built and tested without it."""

import base64
from uuid import UUID, uuid4

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from contracts import TICKET_ALGORITHM, IngestRequest, TicketClaims
from tests.fakes import samples


class FakeBroker:
    def __init__(self, employee_id: str = "employee-1") -> None:
        self._key = Ed25519PrivateKey.generate()
        self.session_id: UUID = uuid4()
        self.employee_id = employee_id

    def ingest_request(self) -> IngestRequest:
        public_key = self._key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        return IngestRequest(
            session_id=self.session_id,
            employee_id=self.employee_id,
            task="Summarize the risks in the contract.",
            document=base64.b64encode(samples.read("contract.txt").encode()),
            company_terms=samples.company_terms(),
            ticket_public_key=public_key.decode(),
        )

    def claims(self) -> TicketClaims:
        return TicketClaims.issue(
            session_id=self.session_id, employee_id=self.employee_id, jti=uuid4()
        )

    def sign(self, claims: TicketClaims) -> str:
        payload = claims.model_dump(mode="json")
        # JWT wants times as seconds, not as ISO strings.
        payload |= {"iat": int(claims.iat.timestamp()), "exp": int(claims.exp.timestamp())}
        return jwt.encode(payload, self._key, algorithm=TICKET_ALGORITHM)
