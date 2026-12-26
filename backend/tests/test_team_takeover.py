import asyncio
import json
from datetime import timedelta
from decimal import Decimal

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import select

from app.agent_runtime import checkpointer, prepared_run_inputs
from app.agent_runtime.e2e_scripted_model import plain_tool_results
from app.agent_runtime.runtime_hydration_guard import post_marker_execution
from app.chat_recovery.fence import fence_for_run, run_fence_scope
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.execution_contract import ChargeLink, Reservation
from app.models.spend_event import SpendEvent
from app.models.team import Split, SplitAttempt
from app.services import conversation_run_worker as worker
from app.services.conversation_run_prepared_recovery import terminalize_orphaned_prepared_runs
from app.team import split, split_wait
from tests.authz import prepared_adapter_testkit as adapter
from tests.authz import prepared_materialization_testkit as kit
from tests.test_team_split import call, prepare_team


@pytest.mark.parametrize("dynamic", [False, True])
@pytest.mark.parametrize(
    "state",
    [
        "ready",
        "listening",
        "listener_changed",
        "answer",
        "user",
        "finished",
        "dispatched",
        "approval_first",
        "connection_first",
        "rejected",
        "partial",
        "changed",
        "tampered",
        "manifest",
        "off",
    ],
)
async def test_replacement(concurrent_sqlite_sessions, db, tmp_path, monkeypatch, dynamic, state):
    from tests.conftest import TestSession

    await restart(db, tmp_path, monkeypatch, dynamic, state, TestSession)


async def restart(db, tmp_path, monkeypatch, dynamic, state, sessions, reader=None, interrupt=None):
    children = set()
    try:
        await _restart(
            db, tmp_path, monkeypatch, dynamic, state, sessions, reader, interrupt, children
        )
    finally:
        for task in children:
            task.cancel()
        await asyncio.gather(*children, return_exceptions=True)


async def _restart(
    db, tmp_path, monkeypatch, dynamic, state, sessions, reader, interrupt, children
):
    registry, seed, prepare = await prepare_team(
        db, tmp_path, monkeypatch, defaults="company" if state == "user" else None
    )
    from app.models.memory import UserMemorySettings
    from app.services.prepared_run_adapter import (
        PreparedRunRequest,
        PreparedRunResolver,
        chat_config_resolver,
    )

    listening = state in {"listening", "listener_changed"}
    if state != "user":
        db.add(UserMemorySettings(user_id=seed.user.id, memory_write_policy="off"))
        await db.commit()
    ctx = seed.graph.context
    prepare = PreparedRunResolver(
        PreparedRunRequest(
            ctx,
            chat_config_resolver(seed.user, ctx),
            tmp_path,
            messages_history=[{"role": "user", "content": "hi"}],
            team_split=True,
        )
    )
    saver = checkpointer.get_checkpointer()
    calls = []

    milestones = {key: asyncio.Event() for key in ("reply", "sent", "heard", "finished")}
    scripts = install_model(monkeypatch, calls, dynamic, seed, state, milestones)
    if interrupt:
        calls.extend(await interrupt(seed))
        if state == "before":
            assert not calls
            await launch_unmarked(db, seed, monkeypatch, reader, scripts, calls, sessions)
            return
        old = fence_for_run(await db.get_one(ConversationRun, seed.run_id, populate_existing=True))
    else:
        lease, _ = await adapter.materialize(seed, prepare, scripts)
        assert prepare.execution_cfg
        run = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
        old = fence_for_run(run).with_config(prepare.execution_cfg)
        await db.commit()
        original = split.authorize
        paused = asyncio.Event()

        async def stop_before_dispatch(item, child, description):
            if listening and item.listen:
                return await original(item, child, description)
            if state == "dispatched":
                assert await original(item, child, description)
            raise asyncio.CancelledError

        progress = split_wait.wait_for_progress
        pause_saved = asyncio.Event()

        async def hold(item, qid):
            pause_saved.set()
            await asyncio.Event().wait()

        from contextlib import asynccontextmanager

        open_session = split_wait.open_run_session
        parked = asyncio.Event()

        @asynccontextmanager
        async def freeze_listener(fence):
            async with open_session(fence) as transaction:
                yield transaction
            child = split.child_scope.get()
            if child and child.listen:
                parked.set()
                await asyncio.Event().wait()

        async def pause(entry, workers):
            children.update(item.worker for item in workers.values() if item.worker)
            if state in {"answer", "user"}:
                if "answer" not in calls:
                    await progress(entry, workers)
                    return
                await pause_saved.wait()
            elif listening:
                await parked.wait()
                await wait_for_listener(db, seed.run_id)
            else:
                await entry.ready.wait()
            paused.set()
            await asyncio.Event().wait()

        with monkeypatch.context() as patch:
            if state in {"answer", "user"}:
                patch.setattr(split_wait, "try_resume", hold)
            elif state != "finished":
                patch.setattr(split, "authorize", stop_before_dispatch)
            if listening:
                patch.setattr(split_wait, "open_run_session", freeze_listener)
            patch.setattr(split_wait, "wait_for_progress", pause)
            with run_fence_scope(old), post_marker_execution(str(run.id)):
                running = asyncio.create_task(
                    lease.runnable.ainvoke(
                        {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
                    )
                )
                signal = asyncio.create_task(paused.wait())
                await asyncio.wait(
                    [running, signal], timeout=60, return_when=asyncio.FIRST_COMPLETED
                )
                if running.done():
                    await running
                assert paused.is_set()
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)
    assert (
        await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
    ).metadata_json.get("team_wait_head")
    await db.commit()
    await registry.terminalize(seed.run_id)
    from app.agent_runtime import prepared_child_launch

    monkeypatch.setattr(prepared_child_launch, "_ledger", prepared_child_launch.ChildLaunchLedger())
    replacement = kit.fresh_registry(monkeypatch)
    monkeypatch.setattr(checkpointer, "get_checkpointer", lambda: reader or saver)
    monkeypatch.setattr(
        prepared_run_inputs, "materializer_seams", lambda: kit.seams(kit.ScriptedFactory(scripts))
    )
    tasks = worker.RunTaskRegistry(worker_instance_id="replacement")
    monkeypatch.setattr(worker, "get_run_task_registry", lambda: tasks)

    from app.database import tenant_sessions

    scoped = tenant_sessions(ctx, maker=sessions)

    async def sweep():
        return await terminalize_orphaned_prepared_runs(
            session_factory=scoped, stale_before=utc_now_naive() + timedelta(seconds=1)
        )

    assert not await terminalize_orphaned_prepared_runs(
        session_factory=scoped, stale_before=utc_now_naive() - timedelta(hours=1)
    )
    assert not tasks.active_run_ids()
    if state == "user":
        from app.models.team import Message
        from app.team.history import Choice, decide

        assert not await sweep()
        assert not tasks.active_run_ids() and not replacement.active_run_ids()
        q = (await db.scalars(select(Message).filter_by(source_run_id=seed.run_id))).one()
        assert q.decision == "user" and not q.accepted_at
        await decide(
            db,
            ctx,
            old.conversation_id,
            q.team_id,
            q.id,
            Choice(version=q.version, action="answer", text="서울 조사"),
        )
        await db.commit()
    if state in {"approval_first", "connection_first", "rejected", "partial"}:
        from datetime import UTC, datetime

        from app.models.approval_request import ApprovalRequest
        from app.models.tool_connection_wait import ToolConnectionWait

        common = {
            "tenant_id": ctx.tenant_id,
            "org_id": ctx.org_id,
            "conversation_id": old.conversation_id,
            "agent_id": seed.graph.agent_id,
        }
        approval = ApprovalRequest(
            **common,
            run_id=seed.run_id,
            interrupt_id="interrupt",
            subject_user_id=ctx.user_id,
            decider_user_id=ctx.user_id,
            source="subagent",
            args_digest="0" * 64,
            expires_at=datetime.now(UTC) + timedelta(minutes=10),
        )
        connection = ToolConnectionWait(
            **common,
            user_id=ctx.user_id,
            source_run_id=seed.run_id,
            target_kind="checkpoint",
            slots=[],
            status="waiting",
        )
        db.add_all([approval, connection])
        await db.commit()
        for gate in (
            ("approval", "connection") if state == "approval_first" else ("connection", "approval")
        ):
            assert not await sweep()
            assert not tasks.active_run_ids() and not replacement.active_run_ids()
            assert (
                await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
            ).owner_generation == old.generation
            if gate == "approval":
                from app.approvals.service import Claim, claim

                decisions = {"rejected": ["reject"], "partial": ["approve", "reject"]}.get(
                    state, ["approve"]
                )
                assert await claim(
                    db, Claim(seed.run_id, {"interrupt": decisions}, "chat", ctx.user_id)
                )
            else:
                connection.status = "released"
                connection.continuation = "awaiting_other_slots"
            await db.commit()
    if state == "changed":
        from app.models.agent import Agent

        (await db.get_one(Agent, seed.child_agent_id)).system_prompt = "different"
        await db.commit()
    if state == "tampered":
        (await db.scalars(select(Split).filter_by(run_id=seed.run_id))).one().arguments_digest = (
            "0" * 64
        )
        await db.commit()
    if state == "manifest":
        from app.agent_runtime.tool_manifest import with_manifest

        target = await db.get_one(ConversationRun, seed.run_id)
        target.metadata_json = with_manifest(target.metadata_json, "changed tool instructions")
        await db.commit()
    if state == "off":
        from app.config import settings

        monkeypatch.setattr(settings, "team_split_enabled", False)
    if state == "listener_changed":
        from app.team import split_checkpoint

        proof = split_checkpoint.paused_proof

        async def changed(saver, item, qid):
            original = await proof(saver, item, qid)
            return original if qid is not None else "0" * 64

        monkeypatch.setattr(split_checkpoint, "paused_proof", changed)
    failed = await sweep()
    if state in {
        "rejected",
        "partial",
        "changed",
        "tampered",
        "manifest",
        "off",
        "listener_changed",
    }:
        assert failed == [seed.run_id]
        assert (
            not tasks.active_run_ids() and not replacement.active_run_ids() and calls == ["parent"]
        )
        return
    if state == "dispatched":
        assert failed == [seed.run_id]
        assert calls == ["parent"]
        assert (
            await db.scalars(select(Split.state).filter_by(run_id=seed.run_id))
        ).one() == "review"
        return
    assert not failed
    if not interrupt:
        from app.chat_recovery.fence import RunOwnershipLost

        with run_fence_scope(old):
            head = await lease.checkpointer.aget_tuple(
                {"configurable": {"thread_id": str(old.conversation_id), "checkpoint_ns": ""}}
            )
            assert head
            with pytest.raises(RunOwnershipLost):
                await lease.checkpointer.aput_writes(head.config, [("messages", [])], "old")
    task = tasks.get(seed.run_id)
    assert task
    if state == "listening":
        try:
            await asyncio.wait_for(milestones["reply"].wait(), 60)
            assert calls[:4] == ["parent", "writer", "writer", "source"], calls
            async with asyncio.timeout(60):
                await milestones["sent"].wait()
                await milestones["heard"].wait()
            assert sorted(calls[4:6]) == ["source", "writer"], calls
            await asyncio.wait_for(milestones["finished"].wait(), 60)
            assert calls[-1] == "finished", calls
            finished, _ = await asyncio.wait({task}, timeout=60)
            assert task in finished, calls
            await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    else:
        await asyncio.wait_for(task, 60)
    current = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
    if state == "listening":
        assert current.status == "completed", (current.error_code, calls)
        assert calls[:4] == ["parent", "writer", "writer", "source"]
        assert sorted(calls[4:-1]) == ["source", "writer"]
        assert calls[-1] == "finished"
        assert current.owner_generation == old.generation + 1
        assert not replacement.active_run_ids()
        for key in ("writer", "source"):
            generations = (
                await db.execute(
                    select(SplitAttempt.generation, SplitAttempt.state)
                    .join(Split, Split.id == SplitAttempt.invocation_id)
                    .where(Split.run_id == seed.run_id, Split.call_id == key)
                    .order_by(SplitAttempt.generation)
                )
            ).all()
            assert generations == [
                (old.generation, "revoked"),
                (current.owner_generation, "finished"),
            ]
        return
    assert (current.status, current.error_code, calls) == (
        "completed",
        None,
        ["parent", "ask", "answer", "child", "단일 결과"]
        if state in {"answer", "user"}
        else ["parent", "child", "단일 결과"],
    )
    assert current.owner_generation == old.generation + 1
    assert not replacement.active_run_ids()
    if state in {"answer", "user"}:
        from app.models.team import Message

        delivered = (
            await db.scalars(
                select(Message).filter_by(source_run_id=seed.run_id).order_by(Message.sequence)
            )
        ).all()
        assert [r.kind for r in delivered] == [
            "question",
            "decision" if state == "user" else "reply",
        ]
        assert (
            delivered[1].read_at and delivered[1].consuming_generation == current.owner_generation
        )
        event = await db.get_one(SpendEvent, (ctx.tenant_id, delivered[1].model_event_id))
        price = Decimal("0.00001") if state == "user" else Decimal("0.01" if dynamic else "0.02")
        assert (event.tokens_in, event.tokens_out, event.cost_usd) == (3, 2, price * 5)
        billed = (
            await db.scalars(
                select(Reservation)
                .join(ChargeLink, ChargeLink.reservation_id == Reservation.reservation_id)
                .where(ChargeLink.tenant_id == ctx.tenant_id, ChargeLink.event_id == event.event_id)
            )
        ).one()
        assert billed.quote_kind == "fixed" and billed.state == "settled"
        assert billed.actual_amount == event.cost_usd
    attempts = (
        await db.scalars(
            select(SplitAttempt)
            .join(Split, Split.id == SplitAttempt.invocation_id)
            .filter(Split.run_id == seed.run_id)
            .order_by(SplitAttempt.generation)
        )
    ).all()
    assert [a.state for a in attempts] == ["revoked", "finished"]
    assert attempts[0].id != attempts[1].id and attempts[0].lease_digest != attempts[1].lease_digest


@pytest.mark.parametrize("kind", [None, "personal", "company", "legacy"])
async def test_worker_admits_split_with_real_child_config(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch, kind
):
    from app.agent_runtime.langgraph_agent_stream_runner import execute_agent_stream_langgraph
    from app.models.memory import UserMemorySettings
    from app.services.conversation_agent_context import resolve_agent_context
    from tests.authz.prepared_entry_testkit import enable

    _, seed, _ = await prepare_team(db, tmp_path, monkeypatch, defaults=kind)
    if kind is None:
        db.add(UserMemorySettings(user_id=seed.user.id, memory_write_policy="off"))
        await db.commit()
    harness = enable(
        monkeypatch,
        tmp_path,
        seed,
        {name: [AIMessage("ok")] for name in (seed.root_model, seed.child_model)},
    )
    from app.services import prepared_run_children

    monkeypatch.setattr(
        "app.agent_runtime.subagents.resolve_llm_api_key_for_agent",
        prepared_run_children.resolve_llm_api_key_for_agent,
    )
    cfg = await resolve_agent_context(
        db, seed.request.conversation_id, seed.user, context=seed.graph.context, contract_chat=True
    )
    await db.commit()
    assert cfg.subagents_config
    import time

    from app.services.conversation_run_owned_start import prepare_owned_start

    start, _, _ = await prepare_owned_start(
        run_id=seed.run_id,
        conversation_id=seed.request.conversation_id,
        cfg=cfg,
        user=seed.user,
        input_payload={"messages": [{"role": "user", "content": "hi"}]},
        moldy_source="chat",
        executor_fn=execute_agent_stream_langgraph,
        worker_instance_id=worker.get_run_task_registry().worker_instance_id,
        attachment_ids=None,
        config_transform=None,
        started_at=time.monotonic(),
        recovery_fence=None,
    )
    from app.services.prepared_conversation_start import release_unclaimed

    try:
        assert start.binding and len(harness.leases) == 1
        assert any(s.endswith(":start_team_task") for s in harness.leases[0].descriptor_ids)
    finally:
        await release_unclaimed(start)


def install_model(monkeypatch, calls, dynamic, seed, state, milestones=None):
    def step(self, messages, *args, **kwargs):
        messages = plain_tool_results(messages)
        last = messages[-1]
        tools = [m for m in messages if isinstance(m, ToolMessage)]
        if state in {"answer", "user"} and split.child_scope.get() and not tools:
            out = call("list_teammates", "members")
        elif (
            state in {"answer", "user"}
            and split.child_scope.get()
            and tools[-1].name == "list_teammates"
        ):
            calls.append("ask")
            out = call(
                "send_team_message",
                "ask",
                kind="question",
                to=json.loads(str(tools[-1].content))[0]["id"],
                text="어느 지역인가요?",
                required=True,
            )
        elif split.child_scope.get():
            if state in {"answer", "user"}:
                assert "서울 조사" in str(last.content)
            calls.append("child")
            out = AIMessage("단일 결과", id="single")
        elif state in {"answer", "user"} and "어느 지역인가요?" in str(last.content):
            import re

            found = re.search(r"question_id[^0-9a-f]+([0-9a-f-]{36})", str(last.content))
            assert found
            calls.append("answer")
            if state == "user":
                out = call(
                    "request_user_decision",
                    "user",
                    question_id=found.group(1),
                    reason="조사 지역을 정해 주세요.",
                )
            else:
                out = call(
                    "reply_team_message", "answer", question_id=found.group(1), text="서울 조사"
                )
        elif state in {"answer", "user"} and tools and "단일 결과" not in str(last.content):
            assert len(tools) < 6
            out = call(
                split.WAIT,
                f"collect-{len(tools)}",
                task_id=json.loads(str(tools[0].content))["task_id"],
            )
        elif isinstance(last, ToolMessage) and last.name == split.START:
            out = call(split.WAIT, "collect", task_id=json.loads(str(last.content))["task_id"])
        elif isinstance(last, ToolMessage):
            calls.append(json.loads(str(last.content)).get("result"))
            out = AIMessage("확인 완료", id="final")
        else:
            calls.append("parent")
            out = call(
                split.START,
                "launch",
                subagent_type=split.TEMP if dynamic else seed.child_name,
                description="조사",
            )
        out.usage_metadata = {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}
        return ChatResult(generations=[ChatGeneration(message=out)])

    if state in {"listening", "listener_changed"}:
        from tests.test_team_split import peer_model

        peer = peer_model(seed, not dynamic, calls)

        def peer_step(self, messages, *args, **kwargs):
            result = peer(self, messages, *args, **kwargs)
            if milestones is not None:
                message = result.generations[0].message
                assert isinstance(message, AIMessage)
                if message.tool_calls and message.tool_calls[0]["name"] == "reply_team_message":
                    milestones["reply"].set()
                elif message.id in ("sent", "heard"):
                    milestones[message.id].set()
                elif message.content == "finished":
                    milestones["finished"].set()
            return result

        step = peer_step
    monkeypatch.setattr(kit.GuardedScriptedModel, "_generate", step)
    return {name: [AIMessage("unused")] for name in (seed.root_model, seed.child_model)}


async def launch_unmarked(db, seed, monkeypatch, reader, scripts, calls, sessions):
    from app.agent_runtime.langgraph_agent_stream_runner import execute_agent_stream_langgraph
    from app.database import tenant_session
    from app.services import prepared_run_children
    from app.services.conversation_agent_context import resolve_agent_context

    queued = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
    assert (
        queued.status == "queued"
        and not queued.runtime_materialized_at
        and not queued.runtime_materialization_sha256
    )
    await db.commit()
    monkeypatch.setattr(
        "app.agent_runtime.subagents.resolve_llm_api_key_for_agent",
        prepared_run_children.resolve_llm_api_key_for_agent,
    )
    monkeypatch.setattr(checkpointer, "get_checkpointer", lambda: reader)
    monkeypatch.setattr(worker, "get_checkpointer", lambda: reader)
    monkeypatch.setattr(
        prepared_run_inputs, "materializer_seams", lambda: kit.seams(kit.ScriptedFactory(scripts))
    )
    ctx = seed.graph.context
    async with tenant_session(ctx, maker=sessions) as session:
        cfg = await resolve_agent_context(
            session, seed.request.conversation_id, seed.user, context=ctx, contract_chat=True
        )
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
    await asyncio.wait_for(task, 30)
    run = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
    assert run.status == "completed" and run.owner_generation == 1 and run.recovery_attempts == 0
    assert calls == ["parent", "child", "단일 결과"]
    entry = (await db.scalars(select(Split).filter_by(run_id=seed.run_id))).one()
    assert (
        await db.scalars(select(SplitAttempt.state).filter_by(invocation_id=entry.id))
    ).one() == "finished"


async def test_default_company_memory_requires_review_and_is_root_only(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch
):
    from app.agent_runtime.tools import memory
    from app.models.memory import MemoryProposal, MemoryRecord
    from app.services.prepared_run_adapter import (
        PreparedRunRequest,
        PreparedRunResolver,
        chat_config_resolver,
    )
    from tests.conftest import TestSession

    registry, seed, _ = await prepare_team(db, tmp_path, monkeypatch, defaults="company")
    ctx = seed.graph.context
    monkeypatch.setattr(memory, "async_session", TestSession)
    prepare = PreparedRunResolver(
        PreparedRunRequest(
            ctx,
            chat_config_resolver(seed.user, ctx),
            tmp_path,
            messages_history=[{"role": "user", "content": "hi"}],
            team_split=True,
        )
    )
    scripts = {
        seed.root_model: [
            call("save_user_memory", "pref", content="사용자는 간단한 한국어 요약을 선호합니다."),
            AIMessage("done"),
        ],
        seed.child_model: [AIMessage("unused")],
    }
    lease, _ = await adapter.materialize(seed, prepare, scripts)
    try:
        assert prepare.execution_cfg
        for name in memory.MEMORY_TOOL_NAMES:
            [descriptor] = [d for d in lease.descriptor_ids if d.endswith(":" + name)]
            assert descriptor.startswith("tool:root:")
        run = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
        fence = fence_for_run(run).with_config(prepare.execution_cfg)
        await db.commit()
        with run_fence_scope(fence), post_marker_execution(str(run.id)):
            result = await lease.runnable.ainvoke(
                {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
            )
        [reply] = [str(m.content) for m in result["messages"] if isinstance(m, ToolMessage)]
        assert "memory_proposed" in reply
        assert not await db.scalar(select(MemoryRecord.id))
        assert len((await db.scalars(select(MemoryProposal))).all()) == 1
    finally:
        await registry.terminalize(seed.run_id)


async def wait_for_listener(db, run_id):
    while True:
        pair = await db.execute(
            select(Split.state, SplitAttempt.state)
            .join(SplitAttempt, Split.id == SplitAttempt.invocation_id)
            .where(Split.run_id == run_id, Split.call_id == "source")
        )
        await db.commit()
        if pair.one_or_none() == ("queued", "executing"):
            break
        await asyncio.sleep(0.05)
