"""Telling a lost or refused database connection from an error of the work itself.

A connection can fail in three shapes: SQLAlchemy wrapped it and invalidated the
connection; the socket failed before the driver could wrap anything (``OSError``,
``TimeoutError`` included); or the server refused a new connection while it restarts or is
out of slots, which asyncpg raises unwrapped while connecting. A pool that has no
connection to hand out in time is the same condition for a caller that can try again.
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
# For a caller to whom any database error means "unknown, try again later".
CONNECTION_ERRORS = (SQLAlchemyError, OSError, *_REFUSED_WHILE_CONNECTING)


def connection_lost(error: BaseException) -> bool:
    """The statement never ran for want of a connection: safe to try on a fresh session."""
    if isinstance(error, DBAPIError):
        return error.connection_invalidated
    return isinstance(error, (OSError, PoolTimeoutError, *_REFUSED_WHILE_CONNECTING))


__all__ = ["CONNECTION_ERRORS", "connection_lost"]
