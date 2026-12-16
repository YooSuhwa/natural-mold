"""A lost or refused connection is told apart from an error of the work itself."""

from __future__ import annotations

import asyncpg
import pytest
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.database_errors import CONNECTION_ERRORS, connection_lost, connection_out_of_step


def _wrapped(kind: type[DBAPIError], *, invalidated: bool) -> DBAPIError:
    return kind("select 1", {}, Exception("driver"), connection_invalidated=invalidated)


@pytest.mark.parametrize(
    ("error", "lost"),
    [
        (ConnectionRefusedError("connect call failed"), True),
        (TimeoutError("connect timed out"), True),
        (ConnectionResetError("reset by peer"), True),
        (asyncpg.CannotConnectNowError("the database system is starting up"), True),
        (asyncpg.TooManyConnectionsError("sorry, too many clients already"), True),
        (asyncpg.ConnectionDoesNotExistError("connection was closed"), True),
        (PoolTimeoutError("QueuePool limit reached"), True),
        (_wrapped(OperationalError, invalidated=True), True),
        (_wrapped(OperationalError, invalidated=False), False),
        (_wrapped(IntegrityError, invalidated=False), False),
        (asyncpg.UniqueViolationError("duplicate key"), False),
        (asyncpg.InternalClientError("cannot switch to state 12; another operation"), False),
        (RuntimeError("a bug"), False),
    ],
)
def test_only_a_missing_connection_counts_as_lost(error: BaseException, lost: bool) -> None:
    assert connection_lost(error) is lost


def test_a_caller_that_only_retries_later_also_catches_refused_connections() -> None:
    """A protocol out of step after the server closed the connection is trouble to retry
    later too, though it is not a lost connection (the statement may have run)."""
    assert issubclass(asyncpg.CannotConnectNowError, CONNECTION_ERRORS)
    assert issubclass(asyncpg.InternalClientError, CONNECTION_ERRORS)
    assert issubclass(asyncpg.TooManyConnectionsError, CONNECTION_ERRORS)
    assert issubclass(ConnectionRefusedError, CONNECTION_ERRORS)
    assert issubclass(OperationalError, CONNECTION_ERRORS)
    assert not issubclass(RuntimeError, CONNECTION_ERRORS)


@pytest.mark.parametrize(
    ("error", "out_of_step"),
    [
        (asyncpg.InternalClientError("cannot switch to state 12; another operation"), True),
        (asyncpg.ProtocolError("unexpected message"), True),
        (asyncpg.ConnectionDoesNotExistError("connection was closed"), False),
        (_wrapped(OperationalError, invalidated=True), False),
        (RuntimeError("a bug"), False),
    ],
)
def test_a_protocol_out_of_step_is_told_from_a_lost_connection(
    error: BaseException, out_of_step: bool
) -> None:
    """Work that is safe to run again (a state read, a fenced submission) retries it."""
    assert connection_out_of_step(error) is out_of_step
