from typing import Literal

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """Answer of a service that is up."""

    status: Literal["ok"] = Field(description="Always `ok`. A service that is down sends nothing.")
    service: Literal["broker", "vault"] = Field(description="Which service answered.")
