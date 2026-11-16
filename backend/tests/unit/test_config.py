from __future__ import annotations

import pytest
from pydantic import SecretStr, ValidationError

from memreda.core.config import Settings


def test_defaults_are_production_safe() -> None:
    settings = Settings()
    assert settings.env == "prod"
    assert settings.dev_auth_enabled is False


@pytest.mark.parametrize("env", ["dev", "test"])
def test_dev_auth_allowed_outside_production(env: str) -> None:
    settings = Settings(
        env=env,  # type: ignore[arg-type]
        dev_auth_enabled=True,
        dev_auth_secret=SecretStr("x" * 32),
    )
    assert settings.dev_auth_enabled is True


def test_dev_auth_rejected_in_production() -> None:
    with pytest.raises(ValidationError, match="only allowed when MEMREDA_ENV is dev or test"):
        Settings(env="prod", dev_auth_enabled=True)


def test_dev_auth_rejected_when_env_is_unset_but_flag_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MEMREDA_DEV_AUTH_ENABLED", "true")
    with pytest.raises(ValidationError):
        Settings()


def test_reads_prefixed_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEMREDA_ENV", "dev")
    monkeypatch.setenv("MEMREDA_DB_PORT", "55432")
    monkeypatch.setenv("MEMREDA_DB_APP_PASSWORD", "s3cret")
    settings = Settings()
    assert settings.env == "dev"
    assert settings.db_port == 55432
    assert settings.db_app_password is not None
    assert settings.db_app_password.get_secret_value() == "s3cret"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("env", "staging"),
        ("db_port", 0),
        ("db_port", 70000),
        ("db_name", "Robert'); DROP TABLE x;--"),
        ("db_app_user", "UpperCase"),
        ("db_pool_size", 0),
        ("log_level", "TRACE"),
    ],
)
def test_invalid_values_are_rejected(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        Settings(**{field: value})  # type: ignore[arg-type]


def test_unknown_setting_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(db_hots="typo")  # type: ignore[call-arg]


def test_app_and_migrator_roles_must_differ() -> None:
    with pytest.raises(ValidationError, match="must be different roles"):
        Settings(db_app_user="same", db_migrator_user="same")


def test_secrets_are_hidden_in_repr() -> None:
    settings = Settings(
        db_app_password=SecretStr("app-pw-123"), db_migrator_password=SecretStr("mig-pw-456")
    )
    text = repr(settings) + str(settings)
    assert "app-pw-123" not in text
    assert "mig-pw-456" not in text


def test_database_url_uses_requested_role() -> None:
    settings = Settings(
        db_host="db.local",
        db_port=6543,
        db_name="memreda",
        db_app_password=SecretStr("a"),
        db_migrator_password=SecretStr("m"),
    )
    app_url = settings.database_url("app")
    mig_url = settings.database_url("migrator")
    assert (app_url.username, app_url.password) == ("memreda_app", "a")
    assert (mig_url.username, mig_url.password) == ("memreda_migrator", "m")
    assert app_url.drivername == "postgresql+psycopg"
    assert (app_url.host, app_url.port, app_url.database) == ("db.local", 6543, "memreda")
    assert "a@" not in app_url.render_as_string(hide_password=True)


def test_settings_are_immutable() -> None:
    settings = Settings()
    with pytest.raises(ValidationError):
        settings.env = "dev"  # type: ignore[misc]
