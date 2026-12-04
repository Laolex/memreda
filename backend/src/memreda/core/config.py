"""Application settings, read from ``MEMREDA_*`` environment variables.

Secrets are ``SecretStr`` so they never appear in ``repr`` or logs. Settings are
validated once at startup; invalid configuration stops the process.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Self
from uuid import UUID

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
    # HMAC key for development tokens. Required (>= 32 chars) when dev auth is on.
    dev_auth_secret: SecretStr | None = None
    # Public demonstration (docs/deploy-demo.md): a password exchanges for a short-lived
    # token pinned to one demonstration tenant. Off unless explicitly enabled.
    demo_access_enabled: bool = False
    demo_access_password: SecretStr | None = None
    demo_access_secret: SecretStr | None = None
    demo_tenant_id: UUID | None = None
    demo_token_ttl_seconds: int = Field(default=8 * 3600, ge=300, le=24 * 3600)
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
    # Per-transaction limits for unit-of-work transactions (SET LOCAL).
    db_lock_timeout_ms: int = Field(default=5_000, ge=1, le=600_000)
    db_statement_timeout_ms: int = Field(default=30_000, ge=1, le=3_600_000)

    # Local object storage for uploaded source files (an S3 adapter is pending, D-8).
    object_store_path: Path = Path("var/objects")
    # Synchronous ingestion limits, chosen from measurements (docs/adr/0004). Validate and
    # commit run inside one HTTP request, so raising these needs a new measurement, or the
    # background-job design, first. Keep in step with ingestion.domain.csv_reader.Limits.
    ingest_max_file_bytes: int = Field(default=10_485_760, ge=1, le=1_073_741_824)
    ingest_max_rows: int = Field(default=10_000, ge=1, le=5_000_000)
    ingest_max_columns: int = Field(default=200, ge=1, le=2_000)
    ingest_max_cell_chars: int = Field(default=4_096, ge=1, le=100_000)
    ingest_max_blank_lines: int = Field(default=10_000, ge=0, le=1_000_000)

    @model_validator(mode="after")
    def _dev_auth_only_outside_prod(self) -> Self:
        if self.dev_auth_enabled and self.env not in ("dev", "test"):
            raise ValueError(
                "MEMREDA_DEV_AUTH_ENABLED=true is only allowed when MEMREDA_ENV is dev or test"
            )
        if self.dev_auth_enabled and (
            self.dev_auth_secret is None or len(self.dev_auth_secret.get_secret_value()) < 32
        ):
            raise ValueError("MEMREDA_DEV_AUTH_SECRET of at least 32 characters is required")
        return self

    @model_validator(mode="after")
    def _demo_access_is_complete_and_alone(self) -> Self:
        if not self.demo_access_enabled:
            return self
        if self.dev_auth_enabled:
            raise ValueError("demo access and development auth cannot both be enabled")
        password, secret = self.demo_access_password, self.demo_access_secret
        if password is None or len(password.get_secret_value()) < 20:
            raise ValueError("MEMREDA_DEMO_ACCESS_PASSWORD of at least 20 characters is required")
        if secret is None or len(secret.get_secret_value()) < 32:
            raise ValueError("MEMREDA_DEMO_ACCESS_SECRET of at least 32 characters is required")
        if password.get_secret_value() == secret.get_secret_value():
            raise ValueError("the demo password and the demo signing secret must differ")
        if self.demo_tenant_id is None:
            raise ValueError("MEMREDA_DEMO_TENANT_ID is required when demo access is enabled")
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
