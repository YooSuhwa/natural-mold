"""Telling a lost or refused database connection from an error of the work itself.

A connection can fail in four shapes: SQLAlchemy wrapped it and invalidated the
connection; the socket failed before the driver could wrap anything (``OSError``,
``TimeoutError`` included); the server refused a new connection while it restarts or is
out of slots, which asyncpg raises unwrapped while connecting; or asyncpg read the server's
goodbye before it saw the socket close, so its protocol is out of step and the next
statement raises its ``InternalClientError`` unwrapped. A pool that has no connection to
hand out in time is the same condition for a caller that can try again. The last shape is
connection trouble but not a lost connection: it may come after the statement ran.
"""

from __future__ import annotations

import asyncpg
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

_REFUSED_WHILE_CONNECTING = (
    asyncpg.PostgresConnectionError,
    asyncpg.CannotConnectNowError,
    asyncpg.TooManyConnectionsError,
)
CONNECTION_ERRORS = (
    SQLAlchemyError,
    OSError,
    *_REFUSED_WHILE_CONNECTING,
    asyncpg.InternalClientError,
)


def connection_lost(error: BaseException) -> bool:
    """The statement never ran for want of a connection: safe to try on a fresh session."""
    if isinstance(error, DBAPIError):
        return error.connection_invalidated
    return isinstance(error, (OSError, PoolTimeoutError, *_REFUSED_WHILE_CONNECTING))


def connection_out_of_step(error: BaseException) -> bool:
    """asyncpg's protocol is out of step with a connection the server closed. The statement
    may have run, so only work that is safe to run again tries it on a fresh session."""
    return isinstance(error, asyncpg.InternalClientError)


__all__ = ["CONNECTION_ERRORS", "connection_lost", "connection_out_of_step"]
