"""A lost or refused connection is told apart from an error of the work itself."""

from __future__ import annotations

import asyncpg
import pytest
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.database_errors import CONNECTION_ERRORS, connection_lost


def _wrapped(kind: type[DBAPIError], *, invalidated: bool) -> DBAPIError:
    return kind("select 1", {}, Exception("driver"), connection_invalidated=invalidated)


@pytest.mark.parametrize(
    ("error", "lost"),
    [
        (ConnectionRefusedError("connect call failed"), True),
        (TimeoutError("connect timed out"), True),
        (ConnectionResetError("reset by peer"), True),
        # Raised unwrapped by the driver while a new connection is opened.
        (asyncpg.CannotConnectNowError("the database system is starting up"), True),
        (asyncpg.TooManyConnectionsError("sorry, too many clients already"), True),
        (asyncpg.ConnectionDoesNotExistError("connection was closed"), True),
        (PoolTimeoutError("QueuePool limit reached"), True),
        (_wrapped(OperationalError, invalidated=True), True),
        # The statement reached the database: whether it applied is not known here.
        (_wrapped(OperationalError, invalidated=False), False),
        (_wrapped(IntegrityError, invalidated=False), False),
        (asyncpg.UniqueViolationError("duplicate key"), False),
        (RuntimeError("a bug"), False),
    ],
)
def test_only_a_missing_connection_counts_as_lost(error: BaseException, lost: bool) -> None:
    assert connection_lost(error) is lost


def test_a_caller_that_only_retries_later_also_catches_refused_connections() -> None:
    assert issubclass(asyncpg.CannotConnectNowError, CONNECTION_ERRORS)
    assert issubclass(asyncpg.TooManyConnectionsError, CONNECTION_ERRORS)
    assert issubclass(ConnectionRefusedError, CONNECTION_ERRORS)
    assert issubclass(OperationalError, CONNECTION_ERRORS)
    assert not issubclass(RuntimeError, CONNECTION_ERRORS)
