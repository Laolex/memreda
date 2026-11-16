"""SqlUnitOfWork failure handling without a database."""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import Connection

from memreda.core.config import Settings
from memreda.core.db import create_db_engine
from memreda.core.errors import TransactionFailed
from memreda.core.unit_of_work import SqlUnitOfWork


def test_unreachable_database_is_a_retryable_503() -> None:
    engine = create_db_engine(Settings(env="test", db_port=1, db_connect_timeout_seconds=1))
    bound: list[Connection] = []
    uow = SqlUnitOfWork(
        engine,
        lambda conn, _tenant: bound.append(conn),
        lock_timeout_ms=100,
        statement_timeout_ms=100,
    )
    try:
        with pytest.raises(TransactionFailed) as info, uow.transaction(uuid4()):
            pytest.fail("the block must not run without a connection")
    finally:
        engine.dispose()
    assert (info.value.code, info.value.status) == ("database_unavailable", 503)
    assert info.value.extensions["retryable"] is True
    assert bound == []
