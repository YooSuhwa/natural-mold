from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Final
from uuid import UUID

import anyio
from sqlalchemy import text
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

    conn = await _try_lock(engine, _SKILL_EVALUATION_WORKER_LOCK_ID)
    if conn is None:
        logger.warning("Skill evaluation worker leader lock not acquired; skipping worker")
        return False
    _leader_connection = conn
    logger.info("Skill evaluation worker leader lock acquired")
    return True


async def _try_lock(engine: AsyncEngine, key: int) -> AsyncConnection | None:
    conn = await engine.connect()
    try:
        acquired = bool(
            await conn.scalar(
                text("select pg_try_advisory_lock(:lock_id)"),
                {"lock_id": key},
            )
        )
        await conn.commit()
    except BaseException:
        await _discard(conn)
        raise
    if not acquired:
        await conn.close()
        return None
    return conn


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
            try:
                if not conn.invalidated:
                    await conn.execute(text("select pg_advisory_unlock(:key)"), {"key": key})
                    await conn.commit()
            except BaseException:
                await _discard(conn)
                raise
            finally:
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
    try:
        if not conn.invalidated:
            await conn.execute(
                text("select pg_advisory_unlock(:lock_id)"),
                {"lock_id": _SKILL_EVALUATION_WORKER_LOCK_ID},
            )
            await conn.commit()
    except CONNECTION_ERRORS:
        logger.warning("Skill evaluation worker leader connection lost during release")
    finally:
        await _discard(conn)
