"""Bodies of the calls the broker makes to a vault. See docs/contract.md for the rules."""

import base64
from typing import Annotated, Final, Self
from uuid import UUID

from pydantic import EncodedBytes, EncoderProtocol, Field, model_validator

from contracts.masking import CompanyTerm
from contracts.session import SessionStatus
from contracts.wire import WireModel

MAX_DOCUMENT_BYTES: Final = 1_000_000


# Pydantic's own Base64Bytes skips invalid characters, which would silently change a document.
class _StrictBase64(EncoderProtocol):
    @classmethod
    def decode(cls, data: bytes) -> bytes:
        return base64.b64decode(data, validate=True)

    @classmethod
    def encode(cls, value: bytes) -> bytes:
        return base64.b64encode(value)

    @classmethod
    def get_json_format(cls) -> str:
        return "base64"


class IngestRequest(WireModel):
    """The one document a vault will ever hold, and who may review it."""

    session_id: UUID = Field(description="Session this vault serves.")
    employee_id: str = Field(min_length=1, description="The only person who may open the review.")
    task: str = Field(min_length=1, repr=False, description="What the AI was asked to do.")
    document: Annotated[bytes, EncodedBytes(encoder=_StrictBase64)] = Field(
        repr=False, description="UTF-8 plain text, base64 encoded. At most 1 MB decoded."
    )
    company_terms: tuple[CompanyTerm, ...] = Field(
        default=(), repr=False, description="Values the company always hides."
    )
    ticket_public_key: str = Field(
        description="PEM Ed25519 public key that verifies review tickets."
    )

    @model_validator(mode="after")
    def _limit_document_size(self) -> Self:
        if not 0 < len(self.document) <= MAX_DOCUMENT_BYTES:
            raise ValueError("document is empty or too large")
        return self


class ReleaseResponse(WireModel):
    """Where the session is, with the approved text once there is one."""

    status: SessionStatus = Field(description="Current state of the session.")
    text: str | None = Field(
        default=None,
        repr=False,
        description="Exactly the text the employee approved. Set only when `status` is `approved`.",
    )

    @model_validator(mode="after")
    def _text_only_when_approved(self) -> Self:
        if (self.text is not None) != (self.status is SessionStatus.APPROVED):
            raise ValueError("text must be set when approved, and only then")
        return self


class AnswerRequest(WireModel):
    """The AI's answer, still holding placeholders."""

    answer: str = Field(
        min_length=1, max_length=200_000, repr=False, description="Answer to restore names in."
    )
