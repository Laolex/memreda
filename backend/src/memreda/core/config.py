"""Application settings, read from ``MEMREDA_*`` environment variables.

Secrets are ``SecretStr`` so they never appear in ``repr`` or logs. Settings are
validated once at startup; invalid configuration stops the process.
"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

Environment = Literal["dev", "test", "prod"]
DatabaseRole = Literal["app", "migrator"]

# PostgreSQL identifiers we accept for role and database names: unquoted, lowercase.
_PG_IDENTIFIER = r"^[a-z_][a-z0-9_]{0,62}$"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MEMREDA_",
        extra="forbid",
        frozen=True,
    )

    # Secure default: an unconfigured process behaves as production.
    env: Environment = "prod"
    dev_auth_enabled: bool = False
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    db_host: str = Field(default="127.0.0.1", min_length=1)
    db_port: int = Field(default=5432, ge=1, le=65535)
    db_name: str = Field(default="memreda", pattern=_PG_IDENTIFIER)
    db_app_user: str = Field(default="memreda_app", pattern=_PG_IDENTIFIER)
    db_app_password: SecretStr | None = None
    db_migrator_user: str = Field(default="memreda_migrator", pattern=_PG_IDENTIFIER)
    db_migrator_password: SecretStr | None = None
    db_pool_size: int = Field(default=5, ge=1, le=100)
    db_connect_timeout_seconds: int = Field(default=5, ge=1, le=60)

    @model_validator(mode="after")
    def _dev_auth_only_outside_prod(self) -> Self:
        if self.dev_auth_enabled and self.env not in ("dev", "test"):
            raise ValueError(
                "MEMREDA_DEV_AUTH_ENABLED=true is only allowed when MEMREDA_ENV is dev or test"
            )
        return self

    @model_validator(mode="after")
    def _roles_are_distinct(self) -> Self:
        if self.db_app_user == self.db_migrator_user:
            raise ValueError("db_app_user and db_migrator_user must be different roles")
        return self

    def database_url(self, role: DatabaseRole = "app") -> URL:
        if role == "app":
            user, password = self.db_app_user, self.db_app_password
        else:
            user, password = self.db_migrator_user, self.db_migrator_password
        return URL.create(
            drivername="postgresql+psycopg",
            username=user,
            password=password.get_secret_value() if password is not None else None,
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )
