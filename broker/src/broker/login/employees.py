from typing import Annotated, Any, Self, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from broker.login.hashing import PASSWORD_HASH_PATTERN, TOKEN_HASH_PATTERN

EMPLOYEE_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
VISITOR_PREFIX = "visitor-"
"""Starts the ID of everyone who tries the demo without a login. No employee's ID can."""


def is_visitor(employee_id: str) -> bool:
    return employee_id.startswith(VISITOR_PREFIX)


class Employee(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    id: str = Field(pattern=EMPLOYEE_ID_PATTERN)
    password_hash: str = Field(pattern=PASSWORD_HASH_PATTERN, repr=False)
    mcp_token_hash: str = Field(pattern=TOKEN_HASH_PATTERN, repr=False)

    @field_validator("id")
    @classmethod
    def _refuse_visitors(cls, value: str) -> str:
        if is_visitor(value):
            raise ValueError("IDs that start with visitor- are kept for visitors of the demo")
        return value

    @model_validator(mode="before")
    @classmethod
    def _refuse_unknown_names(cls, value: Any) -> Any:
        # Pydantic's own message would repeat the name, which may be a password in the wrong place.
        if isinstance(value, dict):
            names = cast("dict[Any, Any]", value).keys()
            if not names <= cls.model_fields.keys():
                raise ValueError("an employee has a field that does not exist")
        return cast("Any", value)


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
