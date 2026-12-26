from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class VaultSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BROKER_VAULTS_",
        env_file=".env",
        extra="ignore",
        # A startup error must not print the rejected value, which may be the token.
        hide_input_in_errors=True,
    )

    fly_token: SecretStr = Field(min_length=1)
    service_argv: tuple[str, ...] = Field(min_length=1)
    """The command installed in the template to serve the vault on port 8080."""
