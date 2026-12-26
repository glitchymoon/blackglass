from datetime import UTC, datetime, timedelta
from typing import Annotated, Final, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, PlainSerializer, model_validator

from contracts.wire import WireModel

TICKET_ALGORITHM: Final = "EdDSA"
TICKET_LIFETIME: Final = timedelta(seconds=60)

# JWT times are whole seconds, not ISO strings.
JwtTime = Annotated[
    AwareDatetime,
    PlainSerializer(lambda value: int(value.timestamp()), return_type=int, when_used="json"),
]


class TicketClaims(WireModel):
    """Claims of the signed, single-use JWT that lets one employee into one vault."""

    session_id: UUID = Field(description="The only session this ticket opens.")
    employee_id: str = Field(min_length=1, description="Who logged in at the broker.")
    jti: UUID = Field(description="Unique ticket ID. A vault accepts each one once.")
    iat: JwtTime = Field(description="When the broker signed it.")
    exp: JwtTime = Field(description="At most 60 seconds after `iat`.")

    @model_validator(mode="after")
    def _limit_lifetime(self) -> Self:
        if self.iat.microsecond or self.exp.microsecond:
            raise ValueError("ticket times must be whole seconds")
        if not timedelta(0) < self.exp - self.iat <= TICKET_LIFETIME:
            raise ValueError("ticket lifetime is out of range")
        return self

    @classmethod
    def issue(cls, *, session_id: UUID, employee_id: str, jti: UUID) -> Self:
        """Start the clock now. JWT times are whole seconds, so round before adding."""
        now = datetime.now(UTC).replace(microsecond=0)
        return cls(
            session_id=session_id,
            employee_id=employee_id,
            jti=jti,
            iat=now,
            exp=now + TICKET_LIFETIME,
        )
