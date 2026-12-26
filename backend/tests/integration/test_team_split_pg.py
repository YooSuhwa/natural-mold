import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from tests.authz import prepared_adapter_testkit as adapter
from tests.integration.app_process import APP_PROCESSES
from tests.integration.test_execution_contract import engines as engines
from tests.integration.test_execution_contract import isolated_urls as isolated_urls
from tests.test_team_split import handoff, listening_peer, mixed_peers

pytestmark = pytest.mark.integration


def configure(engines, monkeypatch):
    admin, app = engines
    sessions = async_sessionmaker(app, expire_on_commit=False)
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    seed = adapter.seed_graph

    async def seed_enrolled(*args, **kwargs):
        graph = await seed(*args, **kwargs)
        ctx = graph.context
        monkeypatch.setattr(settings, "execution_contract_trials", {ctx.tenant_id: [ctx.org_id]})
        return graph

    monkeypatch.setattr(adapter, "seed_graph", seed_enrolled)
    for name in (
        "app.database",
        "app.agent_runtime.runtime.usage_guard",
        "app.services.memory_embedder",
        "app.chat_recovery.fence",
        "app.services.conversation_run_worker",
        "app.services.conversation_stream_service",
        "app.services.audit_service",
        "app.services.agent_execution_runtime",
        "app.async_tasks.slots",
    ):
        monkeypatch.setattr(name + ".async_session", sessions)
    return admin, sessions


@pytest.mark.parametrize("late", [False, True])
async def test_mixed_roles_with_rls(engines, monkeypatch, tmp_path, late):
    admin, _ = configure(engines, monkeypatch)
    async with AsyncSession(admin, expire_on_commit=False) as db:
        await mixed_peers(db, tmp_path, monkeypatch, late=late)


async def test_registered_and_temporary_compete_for_last_slot(engines, monkeypatch, tmp_path):
    import asyncio

    from app.team import split, split_checkpoint

    admin, _ = configure(engines, monkeypatch)
    parked = asyncio.Event()
    ready, settled = asyncio.Barrier(2), asyncio.Barrier(2)
    results = {}
    remember = split_checkpoint.remember_pause
    authorize = split.authorize

    async def release(item, question_id):
        await remember(item, question_id)
        assert item.tool_call_id == "first"
        parked.set()

    async def compete(item, child, description):
        name = item.tool_call_id
        if name == "first" or name in results:
            return await authorize(item, child, description)
        await parked.wait()
        await ready.wait()
        results[name] = await authorize(item, child, description)
        await settled.wait()
        return results[name]

    monkeypatch.setattr(split_checkpoint, "remember_pause", release)
    monkeypatch.setattr(split, "authorize", compete)
    async with AsyncSession(admin, expire_on_commit=False) as db:
        await mixed_peers(db, tmp_path, monkeypatch)
    assert results.keys() == {"second", "third"}
    assert sum(results.values()) == 1


@pytest.mark.parametrize("dynamic", [False, True])
@pytest.mark.parametrize(
    "boundary",
    [
        "manual",
        "before",
        "ready",
        "listening",
        "finished",
        "dispatched",
        "answer",
        "user",
        "approval_first",
        "connection_first",
    ],
)
async def test_collect_from_fresh_checkpoint_reader(
    engines, monkeypatch, tmp_path, dynamic, boundary
):
    from uuid import uuid4

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg import AsyncConnection, sql
    from psycopg.conninfo import make_conninfo

    from tests.authz import prepared_materialization_testkit as kit

    admin, sessions = configure(engines, monkeypatch)
    base = admin.url.set(drivername="postgresql").render_as_string(hide_password=False)
    schema = f"team_split_{uuid4().hex}"
    name = sql.Identifier(schema)
    dsn = make_conninfo(base, options=f"-c search_path={schema},public")
    async with await AsyncConnection.connect(base, autocommit=True) as control:
        await control.execute(sql.SQL("CREATE SCHEMA {}").format(name))
        try:
            async with (
                AsyncPostgresSaver.from_conn_string(dsn) as writer,
                AsyncPostgresSaver.from_conn_string(dsn) as reader,
                AsyncSession(admin, expire_on_commit=False) as db,
            ):
                await writer.setup()
                monkeypatch.setattr(kit, "InMemorySaver", lambda: writer)
                if boundary != "manual":
                    from tests.test_team_takeover import restart

                    async def interrupt(seed):
                        return await _kill(engines[1].url, dsn, seed, dynamic, boundary, tmp_path)

                    await restart(
                        db, tmp_path, monkeypatch, dynamic, boundary, sessions, reader, interrupt
                    )
                    return
                await handoff(
                    db, tmp_path, monkeypatch, dynamic, "finished", reader=reader, sessions=sessions
                )
        finally:
            await control.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(name))


def _worker(pipe, url, dsn, seed, dynamic, boundary, tmp_path):
    import asyncio

    asyncio.run(_run(pipe, url, dsn, seed, dynamic, boundary, tmp_path))


async def _run(pipe, url, dsn, seed, dynamic, boundary, tmp_path):
    import asyncio
    from decimal import Decimal

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.agent_runtime import checkpointer
    from app.agent_runtime.langgraph_agent_stream_runner import execute_agent_stream_langgraph
    from app.database import tenant_session
    from app.services import conversation_run_worker as worker
    from app.services import prepared_run_children
    from app.services.conversation_agent_context import resolve_agent_context
    from app.team import split, split_wait
    from tests.authz import prepared_materialization_testkit as kit
    from tests.authz.prepared_entry_testkit import enable
    from tests.feature_setting_helpers import enable_child_instructions
    from tests.test_team_takeover import install_model, wait_for_listener

    ctx = seed.graph.context
    with pytest.MonkeyPatch.context() as patch:
        if boundary != "user":
            settings.team_split_enabled = True
            settings.team_messaging_enabled = True
            settings.team_messaging_budget = Decimal(100)
            settings.execution_contract_trials = {ctx.tenant_id: [ctx.org_id]}
            enable_child_instructions(patch, True)
        adapter.patch_keys(patch)
        patch.setattr(
            "app.agent_runtime.subagents.resolve_llm_api_key_for_agent",
            prepared_run_children.resolve_llm_api_key_for_agent,
        )
        _, sessions = configure((None, create_async_engine(url)), patch)
        async with AsyncPostgresSaver.from_conn_string(dsn) as saver:
            patch.setattr(checkpointer, "get_checkpointer", lambda: saver)
            patch.setattr(worker, "get_checkpointer", lambda: saver)
            calls = []
            kit.meter_scripted_team(patch)
            scripts = install_model(patch, calls, dynamic, seed, boundary)
            enable(patch, tmp_path, seed, scripts)
            from app.agent_runtime import prepared_run_inputs

            patch.setattr(
                prepared_run_inputs,
                "materializer_seams",
                lambda: kit.seams(kit.ScriptedFactory(scripts)),
            )
            if boundary == "before":
                from app.agent_runtime import prepared_run_transaction

                build = prepared_run_transaction.materialize_prepared_lease

                async def stop(*args, **kwargs):
                    await build(*args, **kwargs)
                    pipe.send(calls)
                    await asyncio.Event().wait()

                patch.setattr(prepared_run_transaction, "materialize_prepared_lease", stop)
            original = split.authorize

            async def dispatch(item, child, description):
                if boundary == "listening" and item.listen:
                    return await original(item, child, description)
                if boundary == "dispatched":
                    assert await original(item, child, description)
                raise asyncio.CancelledError

            progress = split_wait.wait_for_progress

            async def hold(item, qid):
                await asyncio.Event().wait()

            async def crash(entry, workers):
                if boundary in {"answer", "user"}:
                    if "answer" not in calls:
                        await progress(entry, workers)
                        return
                elif boundary == "listening":
                    async with tenant_session(ctx, maker=sessions) as observer:
                        await wait_for_listener(observer, seed.run_id)
                else:
                    await entry.ready.wait()
                pipe.send(calls)
                await asyncio.Event().wait()

            if boundary in {"answer", "user"}:
                patch.setattr(split_wait, "try_resume", hold)
            elif boundary != "finished":
                patch.setattr(split, "authorize", dispatch)
            patch.setattr(split_wait, "wait_for_progress", crash)
            async with tenant_session(ctx, maker=sessions) as db:
                cfg = await resolve_agent_context(
                    db, seed.request.conversation_id, seed.user, context=ctx, contract_chat=True
                )
                await db.commit()
            await worker.start_conversation_run(
                run_id=seed.run_id,
                conversation_id=seed.request.conversation_id,
                cfg=cfg,
                user=seed.user,
                input_payload={"messages": [{"role": "user", "content": "hi"}]},
                moldy_source="chat",
                executor_fn=execute_agent_stream_langgraph,
            )
            task = worker.get_run_task_registry().get(seed.run_id)
            assert task
            await task
            raise AssertionError("worker never reached the wait")


async def _kill(url, dsn, seed, dynamic, boundary, tmp_path):
    import asyncio
    import signal

    reader, pipe = APP_PROCESSES.Pipe(False)
    proc = APP_PROCESSES.Process(
        target=_worker, args=(pipe, url, dsn, seed, dynamic, boundary, tmp_path)
    )
    await asyncio.to_thread(proc.start)
    pipe.close()
    try:
        assert await asyncio.to_thread(reader.poll, 120)
        calls = reader.recv()
        proc.kill()
        await asyncio.to_thread(proc.join, 10)
        assert proc.exitcode == -signal.SIGKILL
        return calls
    finally:
        reader.close()
        if proc.is_alive():
            proc.kill()
            await asyncio.to_thread(proc.join, 10)


@pytest.mark.parametrize("registered", [True, False])
async def test_peer_receives_first_question_with_one_slot(
    engines, monkeypatch, tmp_path, registered
):
    admin, _ = configure(engines, monkeypatch)
    async with AsyncSession(admin, expire_on_commit=False) as db:
        await listening_peer(db, tmp_path, monkeypatch, registered=registered)


async def test_rejected_parallel_question_keeps_the_accepted_wait(engines, monkeypatch, tmp_path):
    admin, _ = configure(engines, monkeypatch)
    async with AsyncSession(admin, expire_on_commit=False) as db:
        await listening_peer(db, tmp_path, monkeypatch, registered=True, rejected_peer=True)
