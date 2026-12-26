from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class ReceiptSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BROKER_RECEIPTS_",
        env_file=".env",
        extra="ignore",
        # A startup error must not print the rejected value, which may be a pasted secret.
        hide_input_in_errors=True,
    )

    path: Path
    """The SQLite file. Put it on a disk that outlives the broker. Its folder must exist."""
