from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Final
from uuid import UUID

import anyio
import asyncpg
from sqlalchemy import text
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from app.database import engine
from app.database_errors import CONNECTION_ERRORS

logger = logging.getLogger(__name__)

_SKILL_EVALUATION_WORKER_LOCK_ID: Final = 0x4D4F4C445945564C
_leader_connection: AsyncConnection | None = None


async def _discard(conn: AsyncConnection) -> None:
    with anyio.CancelScope(shield=True):
        try:
            await conn.invalidate()
        finally:
            await conn.close()


async def try_acquire_skill_evaluation_worker_leader() -> bool:
    global _leader_connection
    if _leader_connection is not None:
        return False
    if engine.dialect.name != "postgresql":
        logger.info(
            "Skill evaluation worker leader lock skipped for dialect=%s",
            engine.dialect.name,
        )
        return True

    try:
        conn = await _try_lock(engine, _SKILL_EVALUATION_WORKER_LOCK_ID)
    except CONNECTION_ERRORS:
        logger.warning("Evaluation leader connection unavailable, retrying", exc_info=True)
        return False
    if conn is None:
        logger.debug("Another worker leads skill evaluations")
        return False
    _leader_connection = conn
    logger.info("Skill evaluation worker leader lock acquired")
    return True


async def _checkout(engine: AsyncEngine) -> AsyncConnection:
    return await engine.connect()


async def _try_lock(engine: AsyncEngine, key: int) -> AsyncConnection | None:
    try:
        conn = await _checkout(engine)
    except (asyncpg.TooManyConnectionsError, PoolTimeoutError):
        logger.warning("Evaluation lock deferred: no database capacity")
        return None
    try:
        acquired = bool(
            await conn.scalar(
                text("select pg_try_advisory_lock(:lock_id)"),
                {"lock_id": key},
            )
        )
        await conn.commit()
        if acquired:
            # Session locks outlive transactions. Return the pool slot now, then
            # physically close this connection on release. Budget one leader and
            # at most max_concurrent run sessions in addition to the SQL pool.
            await conn.run_sync(lambda sync: sync.detach())
    except BaseException:
        await _discard(conn)
        raise
    if not acquired:
        await conn.close()
        return None
    # Detaching frees an application pool slot, not a PostgreSQL server slot.
    # Hand the lock back before claiming work if there is no business connection.
    try:
        checkout = await _checkout(engine)
        await checkout.close()
    except BaseException as exc:
        with anyio.CancelScope(shield=True):
            await conn.close()
        if isinstance(exc, (asyncpg.TooManyConnectionsError, PoolTimeoutError)):
            logger.warning("Evaluation lock deferred: no connection left for the transaction")
            return None
        raise
    return conn


def supports_recovery_locks() -> bool:
    # Without per-run advisory locks reconciliation cannot distinguish live work.
    return engine.dialect.name == "postgresql"


async def still_leader() -> bool:
    if engine.dialect.name != "postgresql":
        return True
    conn = _leader_connection
    if conn is None or conn.closed or conn.invalidated:
        return False
    try:
        held = await conn.scalar(
            text("""
                select exists (
                    select 1 from pg_locks where locktype = 'advisory'
                    and pid = pg_backend_pid() and classid::bigint = :high
                    and objid::bigint = :low and objsubid = 1 and granted
                )
            """),
            {
                "high": _SKILL_EVALUATION_WORKER_LOCK_ID >> 32,
                "low": _SKILL_EVALUATION_WORKER_LOCK_ID & 0xFFFFFFFF,
            },
        )
        await conn.commit()
        return bool(held)
    except CONNECTION_ERRORS:
        logger.warning("Evaluation leader connection lost", exc_info=True)
        return False


def _run_key(run_id: UUID) -> int:
    # Use a stable, distinct namespace from the leader and other job types.
    from hashlib import blake2b

    return int.from_bytes(
        blake2b(run_id.bytes, digest_size=8, person=b"skill-eval").digest(), signed=True
    )


@asynccontextmanager
async def own_evaluation(db: AsyncSession, run_id: UUID) -> AsyncIterator[bool]:
    """Keep ownership across S0 commits, without holding an open transaction during model I/O."""
    bind = db.bind
    if bind is None or bind.dialect.name != "postgresql":
        yield True
        return
    pool = bind.engine if isinstance(bind, AsyncConnection) else bind
    key = _run_key(run_id)
    conn = await _try_lock(pool, key)
    if conn is None:
        yield False
        return
    try:
        yield True
    finally:
        with anyio.CancelScope(shield=True):
            await conn.close()


async def claim_recovery(db: AsyncSession, run_id: UUID) -> bool:
    if db.bind is None or db.bind.dialect.name != "postgresql":
        return True
    return bool(
        await db.scalar(text("select pg_try_advisory_xact_lock(:key)"), {"key": _run_key(run_id)})
    )


async def release_skill_evaluation_worker_leader() -> None:
    global _leader_connection
    conn = _leader_connection
    _leader_connection = None
    if conn is None:
        return
    with anyio.CancelScope(shield=True):
        try:
            await conn.close()
        except CONNECTION_ERRORS:
            logger.warning("Skill evaluation worker leader connection lost during release")
