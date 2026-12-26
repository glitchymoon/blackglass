from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from broker.login.hashing import PASSWORD_HASH_PATTERN, TOKEN_HASH_PATTERN

EMPLOYEE_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"


class Employee(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    id: str = Field(pattern=EMPLOYEE_ID_PATTERN)
    password_hash: str = Field(pattern=PASSWORD_HASH_PATTERN, repr=False)
    mcp_token_hash: str = Field(pattern=TOKEN_HASH_PATTERN, repr=False)


class LoginSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BROKER_LOGIN_",
        env_file=".env",
        extra="ignore",
        # A startup error must not print the rejected value, which may be a pasted password.
        hide_input_in_errors=True,
    )

    employees: Annotated[tuple[Employee, ...], Field(min_length=1)]
    """A JSON list. `python -m broker.login` makes it."""

    @model_validator(mode="after")
    def _refuse_shared_values(self) -> Self:
        for values in (
            {employee.id for employee in self.employees},
            {employee.mcp_token_hash for employee in self.employees},
        ):
            if len(values) != len(self.employees):
                raise ValueError("two employees share an ID or an MCP token")
        return self
