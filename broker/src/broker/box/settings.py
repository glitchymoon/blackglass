import httpx2
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class BoxSettings(BaseSettings):
    """Where the Box folder is. There is no Box key here: the Sprites connector holds it."""

    model_config = SettingsConfigDict(
        env_prefix="BROKER_BOX_",
        env_file=".env",
        extra="ignore",
        # A startup error must not print the rejected value, which may be a pasted secret.
        hide_input_in_errors=True,
    )

    api_url: str
    """Stands in for `https://api.box.com/2.0`: the Box connector's gateway URL and path."""

    folder_id: str = Field(pattern=r"^[0-9]+$")
    """The only folder that files are taken from."""

    @field_validator("api_url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        try:
            url = httpx2.URL(value)
        except httpx2.InvalidURL:
            raise ValueError("not a URL") from None
        # A Sprite reaches its gateway over plain HTTP, on a host that exists only inside it.
        secure = url.scheme == "https" or (url.scheme == "http" and url.host == "sprite.internal")
        if not secure or not url.host or url.userinfo or url.query or url.fragment:
            raise ValueError("must be an https or sprite.internal URL, with no login or query")
        return value.rstrip("/")
