import httpx2
from pydantic import Field, FilePath, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


class McpSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BROKER_MCP_",
        env_file=".env",
        extra="ignore",
        # A startup error must not print the rejected value, which may be a pasted secret.
        hide_input_in_errors=True,
    )

    public_url: str
    """Where employees' browsers reach the broker. Approval links start with it."""

    company_terms_file: FilePath
    """JSON list of names to always hide, in the format of `demo/company_terms.json`."""

    allowed_hosts: list[str] = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    """`Host` headers `/mcp` answers to, against DNS rebinding. `name:*` allows any port."""

    max_sessions_per_employee: int = Field(default=2, ge=1)

    wait_seconds: float = Field(default=45, gt=0, le=45)
    """How long `get_approved_context` waits for the employee."""

    @field_validator("public_url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        try:
            url = httpx2.URL(value)
        except httpx2.InvalidURL:
            raise ValueError("not a URL") from None
        secure = url.scheme == "https" or (url.scheme == "http" and url.host in _LOOPBACK)
        if not secure or not url.host or url.userinfo or url.query or url.fragment:
            raise ValueError("must be an https or loopback URL, with no login or query")
        return value.rstrip("/")
