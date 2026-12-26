from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class SessionSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="VAULT_",
        env_file=".env",
        extra="ignore",
        # A startup error must not print the rejected value, which may be the token.
        hide_input_in_errors=True,
    )

    broker_token: SecretStr = Field(min_length=32)
