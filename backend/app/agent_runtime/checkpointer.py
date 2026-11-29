from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from app.agent_runtime.runtime_hydration_guard import assert_pre_marker
from app.config import settings

if TYPE_CHECKING:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

    from app.agent_runtime.lease_checkpoint_saver import LeaseCheckpointSaver

logger = logging.getLogger(__name__)

_pool: AsyncConnectionPool | None = None
_checkpointer: AsyncPostgresSaver | None = None


def _pool_size_kwargs(
    *,
    min_size: int | None = None,
    max_size: int | None = None,
) -> dict[str, int]:
    pool_min_size = max(
        1,
        settings.checkpointer_pool_min_size if min_size is None else min_size,
    )
    pool_max_size = max(
        pool_min_size,
        settings.checkpointer_pool_max_size if max_size is None else max_size,
    )
    return {"min_size": pool_min_size, "max_size": pool_max_size}


async def _check_connection(connection: AsyncConnection) -> None:
    """Refuse a pooled connection that no longer answers, so the pool opens another.

    A connection the database or the network closed while it sat in the pool is replaced
    when it is taken out, before any statement uses it. A statement that was already sent
    is never repeated here: whether it was applied is for its caller to find out.
    """
    from psycopg_pool import AsyncConnectionPool

    await AsyncConnectionPool.check_connection(connection)


async def _needs_setup(pool: AsyncConnectionPool) -> bool:
    """I-06: skip ``setup()`` (it issues CREATE) once every LangGraph migration is recorded.

    With role separation m92 pre-creates the tables and the app role has no
    CREATE privilege on the schema; ``setup()`` would fail even as a no-op.
    """
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg import errors

    try:
        async with pool.connection() as connection:
            cursor = await connection.execute("SELECT max(v) FROM checkpoint_migrations")
            row = await cursor.fetchone()
    except errors.UndefinedTable:
        return True
    latest = len(AsyncPostgresSaver.MIGRATIONS) - 1
    return row is None or row[0] is None or row[0] < latest


async def _setup_schema(
    conn_string: str, pool: AsyncConnectionPool, saver: AsyncPostgresSaver
) -> None:
    from psycopg import AsyncConnection

    # setup() runs CREATE INDEX CONCURRENTLY in autocommit on the saver pool.
    # Hold the gate separately so a one-slot pool can still run its migrations.
    async with await AsyncConnection.connect(conn_string, autocommit=True) as gate:
        while True:
            async with gate.transaction():
                cursor = await gate.execute(
                    "SELECT pg_try_advisory_xact_lock(hashtextextended('moldy.ckpt_schema', 0))"
                )
                if await cursor.fetchone() == (True,):
                    if await _needs_setup(pool):
                        await saver.setup()
                    return
            # A blocking lock query would retain its snapshot, preventing the leader's
            # concurrent index build from completing. Wait outside the transaction.
            await asyncio.sleep(0.1)


async def init_checkpointer(
    conn_string: str,
    *,
    min_size: int | None = None,
    max_size: int | None = None,
) -> None:
    """앱 시작 시 checkpointer 초기화. lifespan에서 호출."""
    global _pool, _checkpointer

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg_pool import AsyncConnectionPool

    if _pool is not None or _checkpointer is not None:
        raise RuntimeError("Checkpointer already initialized")
    pool_size_kwargs = _pool_size_kwargs(min_size=min_size, max_size=max_size)
    candidate_pool: AsyncConnectionPool = AsyncConnectionPool(
        conninfo=conn_string,
        open=False,
        min_size=pool_size_kwargs["min_size"],
        max_size=pool_size_kwargs["max_size"],
        kwargs={"autocommit": True, "prepare_threshold": 0},
        check=_check_connection,
    )
    try:
        await candidate_pool.open()
        candidate_checkpointer = AsyncPostgresSaver(
            conn=candidate_pool  # type: ignore[arg-type]  # Pool도 Conn 인터페이스 호환
        )
        if await _needs_setup(candidate_pool):
            await _setup_schema(conn_string, candidate_pool, candidate_checkpointer)
    except BaseException:  # noqa: BLE001 - ownership boundary must close on cancellation too
        try:
            await candidate_pool.close()
        except Exception:  # noqa: BLE001 - preserve the original setup/open failure
            logger.exception("Failed to close unsuccessful checkpointer candidate")
        raise
    _pool = candidate_pool
    _checkpointer = candidate_checkpointer
    logger.info(
        "Checkpointer initialized (PostgreSQL, pool_min=%s, pool_max=%s)",
        pool_size_kwargs["min_size"],
        pool_size_kwargs["max_size"],
    )


async def shutdown_checkpointer() -> None:
    """앱 종료 시 connection pool 정리. lifespan에서 호출."""
    global _pool, _checkpointer
    pool = _pool
    if pool:
        await pool.close()
    _pool = None
    _checkpointer = None
    logger.info("Checkpointer shut down")


def get_checkpointer() -> AsyncPostgresSaver:
    """checkpointer 싱글턴 반환. 초기화 전 호출 시 RuntimeError."""
    assert_pre_marker("get_checkpointer")
    if _checkpointer is None:
        raise RuntimeError("Checkpointer not initialized. Call init_checkpointer() first.")
    return _checkpointer


async def create_lease_checkpointer(
    *,
    thread_id: str,
    checkpoint_id: str | None,
    run_id: str,
    child_node_names: Iterable[str],
    delta_channels: Sequence[str],
) -> LeaseCheckpointSaver:
    """Capture the run's seed once (caller holds the canonical locks) and bind a saver."""
    from app.agent_runtime.checkpoint_seed import capture_checkpoint_seed
    from app.agent_runtime.lease_checkpoint_namespace import LeaseNamespaceAuthority
    from app.agent_runtime.lease_checkpoint_saver import LeaseCheckpointSaver

    upstream = get_checkpointer()
    names = tuple(child_node_names)
    seed = await capture_checkpoint_seed(
        upstream,
        thread_id=thread_id,
        checkpoint_id=checkpoint_id,
        delta_channels=delta_channels,
        child_node_names=names,
    )
    return LeaseCheckpointSaver(
        upstream,
        seed=seed,
        run_id=run_id,
        namespaces=LeaseNamespaceAuthority(names),
    )


async def delete_thread(thread_id: str) -> None:
    """thread의 모든 checkpoint 데이터를 삭제."""
    if _pool is None:
        return
    async with _pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM checkpoint_writes WHERE thread_id = %s", (thread_id,))
        await conn.execute("DELETE FROM checkpoint_blobs WHERE thread_id = %s", (thread_id,))
        await conn.execute("DELETE FROM checkpoints WHERE thread_id = %s", (thread_id,))
