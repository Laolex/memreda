"""Database connection management (SQLAlchemy 2.x Core, psycopg 3)."""

from __future__ import annotations

from sqlalchemy import Engine, MetaData, create_engine, text

from memreda.core.config import DatabaseRole, Settings

# Deterministic constraint names so Alembic migrations are stable and reviewable.
NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def module_metadata(schema: str) -> MetaData:
    """Return the MetaData for one module's PostgreSQL schema."""
    return MetaData(schema=schema, naming_convention=NAMING_CONVENTION)


def create_db_engine(settings: Settings, role: DatabaseRole = "app") -> Engine:
    """Create an engine. No connection is opened until first use."""
    return create_engine(
        settings.database_url(role),
        pool_size=settings.db_pool_size,
        pool_pre_ping=True,
        connect_args={
            "connect_timeout": settings.db_connect_timeout_seconds,
            "application_name": f"memreda-{role}",
        },
    )


def check_database(engine: Engine) -> None:
    """Raise ``sqlalchemy.exc.SQLAlchemyError`` if the database is unreachable."""
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
