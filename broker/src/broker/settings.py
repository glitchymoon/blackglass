from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BROKER_",
        env_file=".env",
        extra="ignore",
        # A startup error must not print the rejected value, which may be a secret.
        hide_input_in_errors=True,
    )

    host: str = "127.0.0.1"
    port: int | None = Field(default=None, ge=1, le=65535)


def get_settings() -> Settings:
    return Settings()
