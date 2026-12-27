from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class DemoSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BROKER_DEMO_",
        env_file=".env",
        extra="ignore",
        # A startup error must not print the rejected value, which may be a pasted secret.
        hide_input_in_errors=True,
    )

    enabled: bool = False
    """Lets anyone who can reach the broker open a vault, with the sample in it."""

    upload_enabled: bool = False
    """Also lets them upload a text of their own. Does nothing unless `enabled` is set too.

    Leave it off in deployment until the Fly.io checks have proved that vaults are sealed.
    """

    max_sessions: int = Field(default=1, ge=1)
    """How many people can try it at once."""

    document: str = Field(default="Acme services contract", min_length=1)
    """Describes the sample to the document source. Visitors cannot choose another file."""

    answer_file: Path = Path("demo/answer.txt")
    """The prepared answer, with placeholders. Read at startup if the demo is on."""
