"""API and worker processes may be the first to provision the same checkpoint schema."""

from __future__ import annotations

import asyncio
import multiprocessing
import os
from multiprocessing.synchronize import Barrier
from uuid import uuid4

import psycopg
import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg_pool import AsyncConnectionPool
from sqlalchemy.engine import make_url

pytestmark = pytest.mark.integration


def _start_service(dsn: str, barrier: Barrier) -> None:
    from app.agent_runtime import checkpointer

    probe = checkpointer._needs_setup  # noqa: SLF001
    first = True

    async def probe_together(pool: AsyncConnectionPool) -> bool:
        nonlocal first
        result = await probe(pool)
        if first:
            first = False
            # All processes observe the empty schema before any creates it.
            await asyncio.to_thread(barrier.wait, 60)
        return result

    async def start() -> None:
        checkpointer._needs_setup = probe_together  # noqa: SLF001
        await checkpointer.init_checkpointer(dsn, min_size=1, max_size=1)
        await checkpointer.shutdown_checkpointer()

    asyncio.run(start())


def test_concurrent_api_and_worker_start_migrates_checkpoint_schema_once() -> None:
    raw = os.environ.get("INTEGRATION_DATABASE_URL")
    if not raw:
        pytest.skip("INTEGRATION_DATABASE_URL is required")
    url = make_url(raw)
    assert (url.database or "").startswith("moldy_pg_lane_")
    dsn = url.set(drivername="postgresql").render_as_string(hide_password=False)
    schema = f"checkpoint_start_{uuid4().hex}"
    name = sql.Identifier(schema)
    schema_dsn = make_conninfo(dsn, options=f"-c search_path={schema}")
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(3)
    services = [ctx.Process(target=_start_service, args=(schema_dsn, barrier)) for _ in range(3)]
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(name))
        try:
            for service in services:
                service.start()
            for service in services:
                service.join(timeout=90)
            assert [service.exitcode for service in services] == [0, 0, 0]
            rows = admin.execute(
                sql.SQL("SELECT v FROM {}.checkpoint_migrations ORDER BY v").format(name)
            ).fetchall()
            assert [row[0] for row in rows] == list(range(len(AsyncPostgresSaver.MIGRATIONS)))
        finally:
            for service in services:
                if service.is_alive():
                    service.kill()
                    service.join()
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(name))
