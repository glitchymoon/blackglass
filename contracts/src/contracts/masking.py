import re
from enum import StrEnum
from typing import Final

from pydantic import Field

from contracts.wire import WireModel


class ValueKind(StrEnum):
    """What a hidden value is. It is also the first part of its placeholder."""

    COMPANY = "COMPANY"
    PERSON = "PERSON"
    AMOUNT = "AMOUNT"
    EMAIL = "EMAIL"
    PHONE = "PHONE"
    BIRTHDATE = "BIRTHDATE"
    SECRET = "SECRET"  # noqa: S105 - a label, not a credential


PLACEHOLDER_PATTERN: Final = re.compile(rf"\[({'|'.join(ValueKind)})_([1-9][0-9]*)\]")


class CompanyTerm(WireModel):
    """A value the company always wants hidden, such as a client name."""

    value: str = Field(min_length=1, repr=False, description="Exact text to hide.")
    kind: ValueKind = Field(description="How to label it in the masked text.")
