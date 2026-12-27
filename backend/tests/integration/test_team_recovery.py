"""Kill the queueing process on either side of the private continuation commit."""

import asyncio
import signal
from decimal import Decimal
from uuid import uuid4

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection, sql
from psycopg.conninfo import make_conninfo
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.integration.app_process import APP_PROCESSES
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
    reader, worker = APP_PROCESSES.Pipe()
    process = APP_PROCESSES.Process(target=_process, args=(worker, dsn, url, ctx, mid))
    await asyncio.to_thread(process.start)
    worker.close()
    try:
        assert await asyncio.to_thread(reader.poll, 120)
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


@pytest.mark.parametrize("base", ["i118_execution_contract", "b120_image_transport"])
async def test_interrupted_team_upgrade_preserves_legacy_decisions_and_explicit_settings(
    monkeypatch,
    base,
):
    from datetime import UTC, datetime, timedelta

    from alembic.config import Config
    from pydantic import JsonValue
    from sqlalchemy import insert, text
    from sqlalchemy.exc import ProgrammingError

    from alembic import command
    from app.authz.org_context import OrgContext
    from app.config import settings
    from app.feature_settings import TEAM_PARENT, TEAM_PEER
    from app.models.approval_request import ApprovalRequest
    from app.models.conversation_run import ConversationRun
    from app.models.organization import Organization
    from app.models.tool_connection_wait import ToolConnectionWait
    from app.team.settings import TeamPolicy, read_policy, save_policy
    from tests.authz.i06_rls_lab import BACKEND, async_url, rls_lab
    from tests.integration.test_execution_contract import seed_chat

    monkeypatch.setattr(settings, "team_messaging_enabled", False)
    monkeypatch.setattr(settings, "team_split_enabled", False)
    with rls_lab(revision=base) as lab:
        config = Config(str(BACKEND / "alembic.ini"))
        config.set_main_option("script_location", str(BACKEND / "alembic"))
        url = async_url(lab.admin_url)
        config.attributes["database_url"] = url
        engine = create_async_engine(url)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            ctx = OrgContext(uuid4(), uuid4(), uuid4())
            features: dict[str, JsonValue] = {TEAM_PARENT: False, TEAM_PEER: True}
            async with sessions() as db:
                cid, aid = await seed_chat(db, ctx, before_moldy_marker=True)
                org = await db.get_one(Organization, ctx.org_id)
                org.settings = {"features": features}
                common = {
                    "tenant_id": ctx.tenant_id,
                    "org_id": ctx.org_id,
                    "agent_id": aid,
                    "conversation_id": cid,
                }
                run_id = uuid4()
                values = {
                    **common,
                    "user_id": ctx.user_id,
                    "source": "chat",
                    "status": "interrupted",
                    "interrupt_id": "legacy",
                }
                await db.execute(insert(ConversationRun).values(id=run_id, **values))
                approval_id = uuid4()
                await db.execute(
                    insert(ApprovalRequest).values(
                        id=approval_id,
                        **common,
                        subject_user_id=ctx.user_id,
                        decider_user_id=ctx.user_id,
                        run_id=run_id,
                        interrupt_id="legacy",
                        args_digest="b" * 64,
                        source="chat",
                        expires_at=datetime.now(UTC) + timedelta(minutes=10),
                    )
                )
                wait = ToolConnectionWait(
                    **common,
                    user_id=ctx.user_id,
                    source_run_id=run_id,
                    target_kind="checkpoint",
                    slots=[{"id": "legacy"}],
                    status="waiting",
                )
                db.add(wait)
                await db.execute(text("CREATE TABLE team_tasks (sentinel integer)"))
                await db.commit()

            async def check_legacy():
                async with sessions() as db:
                    old = (
                        await db.execute(
                            select(
                                ConversationRun.id,
                                ConversationRun.status,
                                ConversationRun.interrupt_id,
                            ).filter_by(id=run_id)
                        )
                    ).one()
                    decision = (
                        await db.execute(
                            select(
                                ApprovalRequest.run_id,
                                ApprovalRequest.status,
                                ApprovalRequest.decider_user_id,
                            ).filter_by(id=approval_id)
                        )
                    ).one()
                    connection = await db.get_one(ToolConnectionWait, wait.id)
                    assert old.status == "interrupted" and old.interrupt_id == "legacy"
                    assert decision.run_id == old.id and decision.status == "pending"
                    assert connection.source_run_id == old.id and connection.status == "waiting"
                    assert (
                        connection.slots == [{"id": "legacy"}]
                        and not connection.continuation_run_id
                    )
                    assert connection.user_id == decision.decider_user_id == ctx.user_id
                    assert (await db.get_one(Organization, ctx.org_id)).settings == {
                        "features": features
                    }

            with pytest.raises(ProgrammingError, match="team_tasks.*already exists"):
                await asyncio.to_thread(command.upgrade, config, "c7118_team_calls")
            async with sessions() as db:
                assert await db.scalar(text("SELECT version_num FROM alembic_version")) == base
                assert not await db.scalar(text("SELECT to_regclass('team_settings')"))
                await db.execute(text("DROP TABLE team_tasks"))
                await db.commit()
            await check_legacy()
            for _ in range(2):
                await asyncio.to_thread(command.upgrade, config, "c7118_team_calls")
                await check_legacy()
            async with sessions() as db:
                assert (await read_policy(db, ctx, aid)).revision == 0
                await save_policy(
                    db, ctx, aid, TeamPolicy(revision=0, team_parent=False, team_peer=False)
                )
                await db.commit()
            with pytest.raises(RuntimeError, match="team evidence must be retained"):
                await asyncio.to_thread(command.downgrade, config, base)
            await check_legacy()
            async with sessions() as db:
                assert (
                    await db.scalar(text("SELECT version_num FROM alembic_version"))
                    == "c7118_team_calls"
                )
                assert (await read_policy(db, ctx, aid)).revision == 1
                assert await db.scalar(text("SELECT to_regclass('team_messages')"))
        finally:
            await engine.dispose()


def _cut_batch(pipe, url, root, child, boundary):
    async def run():
        from app.chat_recovery import fence
        from app.config import settings
        from app.database import tenant_session
        from app.team.live import claim_next, observe_output
        from app.team.messages import send

        ctx = root.fence.tenant
        settings.db_rls_enabled = True
        settings.team_messaging_budget = Decimal("100")
        settings.execution_contract_mode = "enforce"
        settings.execution_contract_trials = {ctx.tenant_id: [ctx.org_id]}
        fence.async_session = async_sessionmaker(create_async_engine(url), expire_on_commit=False)
        async with tenant_session(ctx, maker=fence.async_session) as db:
            row = await send(db, child, "39", "share", "본문 39", to=root.task_id)
            await db.flush()
            if boundary != "before":
                await db.commit()
            if boundary == "reserved":
                from app.team import delivery

                async def paused(*args, **kwargs):
                    pipe.send(row.id)
                    pipe.recv()
                    raise AssertionError

                with pytest.MonkeyPatch.context() as patch, fence.run_fence_scope(root.fence):
                    patch.setattr(delivery, "claim_effect", paused)
                    await claim_next(root.fence)
                raise AssertionError
            if boundary in ("dispatched", "output", "unproven"):
                with fence.run_fence_scope(root.fence):
                    items = await claim_next(root.fence)
                    assert len(items) == 5
                    if boundary == "output":
                        await observe_output(root.fence, set(items), "unconfirmed", uuid4())
                    elif boundary == "unproven":
                        await observe_output(root.fence, set(items), None, None)
            pipe.send(row.id)
            pipe.recv()

    asyncio.run(run())


@pytest.mark.parametrize(
    "boundary", ["before", "committed", "reserved", "dispatched", "output", "unproven"]
)
async def test_takeover_preserves_35_consumed_and_5_unread(engines, monkeypatch, boundary):
    from dataclasses import replace

    from app.chat_recovery import fence
    from app.database import tenant_session
    from app.models.execution_contract import Attempt, Reservation
    from app.models.team import Message
    from app.team.live import claim_next
    from app.team.messages import send
    from tests.integration.test_team_messages import _batch_team, _consume_batch

    sessions, root, children = await _batch_team(engines, monkeypatch)
    ctx = root.fence.tenant
    ids = []
    async with tenant_session(ctx, maker=sessions) as db:
        for i in range(39):
            row = await send(db, children[i % 7], str(i), "share", f"본문 {i}", to=root.task_id)
            ids.append(row.id)
            await db.commit()
            if i == 34:
                await _consume_batch(sessions, root, ids, monkeypatch, count=35)
    reader, worker = APP_PROCESSES.Pipe()
    child = children[39 % 7]
    proc = APP_PROCESSES.Process(
        target=_cut_batch, args=(worker, engines[1].url, root, child, boundary)
    )
    await asyncio.to_thread(proc.start)
    worker.close()
    try:
        assert await asyncio.to_thread(reader.poll, 120)
        last = reader.recv()
    finally:
        proc.kill()
        await asyncio.to_thread(proc.join, 10)
        reader.close()
    assert proc.exitcode == -signal.SIGKILL
    proc.close()
    async with tenant_session(ctx, maker=sessions) as db:
        run = await fence.lock_run_fence(db, root.fence)
        token = fence.claim_run_owner(run, "replacement")
        await db.commit()
        with pytest.raises(fence.RunOwnershipLost):
            await send(db, child, "old", "share", "이전 워커", to=root.task_id)
        await db.rollback()
        for _ in range(2):
            saved = await send(
                db, replace(child, fence=token), "39", "share", "본문 39", to=root.task_id
            )
            await db.commit()
            assert (saved.id == last) == (boundary != "before")
        started = boundary in ("dispatched", "unproven", "output")
        if boundary == "reserved":
            from app.models.team import Delivery

            old_hold = await db.scalar(select(Delivery.reservation_id).filter_by(active=True))
            assert old_hold
            with fence.run_fence_scope(token):
                assert list(await claim_next(token)) == [*ids[35:], saved.id]
            assert (
                await db.scalar(
                    select(Delivery.reservation_id).filter_by(
                        active=True, state="dispatched", generation=token.generation
                    )
                )
                == old_hold
            )
            started = True
        if started:
            with fence.run_fence_scope(token):
                assert await claim_next(token) == {}
        rows = list(
            await db.scalars(
                select(Message).order_by(Message.sequence).execution_options(populate_existing=True)
            )
        )
        assert [m.id for m in rows] == [*ids, saved.id]
        assert all(m.read_at and m.state == "consumed" for m in rows[:35])
        assert len({m.model_event_id for m in rows[:35]}) == 1
        assert all(not m.read_at and not m.consuming_checkpoint for m in rows[35:])
        state = "review" if boundary == "unproven" else "inflight" if started else "next"
        assert {m.state for m in rows[35:]} == {state}
        assert all(bool(m.model_event_id) == (boundary == "output") for m in rows[35:])
        expected = 2 if started else 1
        assert len((await db.scalars(select(Reservation))).all()) == expected
        assert len((await db.scalars(select(Attempt))).all()) == expected
