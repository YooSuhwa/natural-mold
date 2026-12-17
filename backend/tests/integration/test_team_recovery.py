"""Kill the queueing process on either side of the private continuation commit."""

import asyncio
import multiprocessing
import signal
from decimal import Decimal
from uuid import uuid4

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection, sql
from psycopg.conninfo import make_conninfo
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.integration.test_execution_contract import engines as engines
from tests.integration.test_execution_contract import isolated_urls as isolated_urls
from tests.integration.test_team_messages import pg_slot

pytestmark = pytest.mark.integration


def _process(pipe, dsn, app_url, ctx, mid):
    asyncio.run(_queue(pipe, dsn, app_url, ctx, mid))


async def _queue(pipe, dsn, app_url, ctx, mid):
    from app.agent_runtime import checkpointer
    from app.config import settings
    from app.database import tenant_session
    from app.feature_settings import ASYNC_MAX_CONCURRENT
    from app.team.wakeup import queue_reply
    from tests.test_async_task_turns import _limit
    from tests.test_async_tasks import enable_background_work

    with pytest.MonkeyPatch.context() as patch:
        enable_background_work(patch)
        _limit(patch, ASYNC_MAX_CONCURRENT, 1)
        settings.db_rls_enabled = True
        settings.team_messaging_enabled = True
        settings.team_messaging_budget = Decimal("100")
        settings.execution_contract_mode = "enforce"
        settings.execution_contract_trials = {ctx.tenant_id: [ctx.org_id]}
        sessions = async_sessionmaker(create_async_engine(app_url), expire_on_commit=False)
        async with AsyncPostgresSaver.from_conn_string(dsn) as saver:
            patch.setattr(checkpointer, "get_checkpointer", lambda: saver)
            async with tenant_session(ctx, maker=sessions) as db:
                run = await queue_reply(db, ctx, mid)
                assert run
                await db.flush()
                pipe.send(("flushed", run))
                if pipe.recv() == "commit":
                    await db.commit()
                    pipe.send(("committed", run))
                    pipe.recv()


async def _interrupt(dsn, url, ctx, mid, commit):
    spawn = multiprocessing.get_context("spawn")
    reader, worker = spawn.Pipe()
    process = spawn.Process(target=_process, args=(worker, dsn, url, ctx, mid))
    process.start()
    worker.close()
    try:
        assert await asyncio.to_thread(reader.poll, 60)
        state, run = reader.recv()
        assert state == "flushed" and run
        if commit:
            reader.send("commit")
            assert await asyncio.to_thread(reader.poll, 30)
            assert reader.recv() == ("committed", run)
    finally:
        process.kill()
        await asyncio.to_thread(process.join, 10)
        reader.close()
    assert process.exitcode == -signal.SIGKILL
    process.close()
    return run


async def test_restart_from_durable_interrupt(engines, monkeypatch, tmp_path):
    from app.models.team import Delivery
    from tests.test_async_tasks import OWNER

    admin, app = engines
    sessions = async_sessionmaker(admin)
    base = admin.url.set(drivername="postgresql").render_as_string(hide_password=False)

    schema = f"team_resume_{uuid4().hex}"
    dsn = make_conninfo(base, options=f"-c search_path={schema}")

    async def crash(mid):
        lost = await _interrupt(dsn, app.url, OWNER, mid, False)
        async with sessions() as db:
            assert not await db.scalar(select(Delivery.id).filter_by(message_id=mid))
        saved = await _interrupt(dsn, app.url, OWNER, mid, True)
        assert lost != saved
        async with sessions() as db:
            assert (
                await db.scalars(select(Delivery.run_id).filter_by(message_id=mid))
            ).one() == saved

    name = sql.Identifier(schema)
    async with await AsyncConnection.connect(base, autocommit=True) as control:
        await control.execute(sql.SQL("CREATE SCHEMA {}").format(name))
        try:
            async with AsyncPostgresSaver.from_conn_string(dsn) as saver:
                await saver.setup()
                await pg_slot(engines, monkeypatch, tmp_path, saver=saver, crash=crash)
        finally:
            await control.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(name))
