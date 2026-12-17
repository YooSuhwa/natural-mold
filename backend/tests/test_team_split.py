import json
from decimal import Decimal

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.agent_runtime.runtime_hydration_guard import post_marker_execution
from app.chat_recovery.fence import fence_for_run, run_fence_scope
from app.config import settings
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.model import Model
from app.models.organization import Organization
from app.team.settings import Policy, save_policy
from tests.authz import prepared_adapter_testkit as adapter
from tests.authz import prepared_materialization_testkit as kit
from tests.feature_setting_helpers import enable_child_instructions


def call(tool, key, **args):
    return AIMessage("", tool_calls=[{"id": key, "name": tool, "args": args}])


async def prepare_team(db, tmp_path, monkeypatch):
    registry = kit.fresh_registry(monkeypatch)
    adapter.patch_keys(monkeypatch)
    enable_child_instructions(monkeypatch, True)
    monkeypatch.setattr(settings, "team_messaging_enabled", True)
    monkeypatch.setattr(settings, "team_split_enabled", True)
    monkeypatch.setattr(settings, "team_messaging_budget", Decimal(100))
    seed = await adapter.seed(db, admit_chat=True)
    from sqlalchemy import delete

    await db.execute(delete(adapter.AgentMcpToolLink).filter_by(agent_id=seed.graph.agent_id))
    ctx = seed.graph.context
    org = await db.get_one(Organization, ctx.org_id)
    org.settings = {
        **(org.settings or {}),
        "features": {"agents.team_parent": True, "agents.team_peer": True},
    }
    for i, aid in enumerate((seed.graph.agent_id, seed.child_agent_id), 1):
        agent = await db.get_one(Agent, aid)
        model = await db.get_one(Model, agent.model_id)
        model.context_window, model.max_output_tokens = 1000, 100
        model.cost_per_input_token = model.cost_per_output_token = Decimal(i) / 100
        await save_policy(db, ctx, aid, Policy(revision=0, team_parent=True, team_peer=True))
    await db.commit()
    return registry, seed, adapter.resolver(seed, tmp_path)


@pytest.mark.parametrize("dynamic", [False, True])
async def test_split_returns_once(concurrent_sqlite_sessions, db, tmp_path, monkeypatch, dynamic):
    registry, seed, prepare = await prepare_team(db, tmp_path, monkeypatch)
    role = "temporary-researcher" if dynamic else seed.child_name
    observed = []
    generate = kit.GuardedScriptedModel._generate

    def step(self, messages, *args, **kwargs):
        last = messages[-1]
        observed.append(str(last.content))
        if dynamic and str(last.content) == "시장 조사":
            return ChatResult(
                generations=[
                    ChatGeneration(message=AIMessage("조사 결과 123", id="dynamic-answer"))
                ]
            )
        out = generate(self, messages, *args, **kwargs)
        if isinstance(last, ToolMessage) and last.name == "start_team_task":
            assert "task_id" in json.loads(str(last.content)), observed[-2:]
            mid = json.loads(str(last.content))["task_id"]
            out.generations[0].message = call("wait_team_task", "collect", task_id=mid)
        elif (
            isinstance(last, ToolMessage)
            and last.name == "wait_team_task"
            and last.tool_call_id == "collect"
        ):
            assert "task_id" in json.loads(str(last.content)), observed[-2:]
            mid = json.loads(str(last.content))["task_id"]
            out.generations[0].message = call("wait_team_task", "again", task_id=mid)
        return out

    monkeypatch.setattr(kit.GuardedScriptedModel, "_generate", step)
    answer = AIMessage("조사 결과 123", id="actual-child")
    scripts = {
        seed.root_model: [
            call("start_team_task", "launch", subagent_type=role, description="시장 조사"),
            AIMessage("accepted"),
            AIMessage("got"),
            AIMessage("done"),
        ],
        seed.child_model: [answer],
    }
    lease, _ = await adapter.materialize(seed, prepare, scripts)
    try:
        assert any(i.endswith(":start_team_task") for i in lease.descriptor_ids)
        assert prepare.execution_cfg
        run = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
        fence = fence_for_run(run).with_config(prepare.execution_cfg)
        await db.commit()
        with run_fence_scope(fence), post_marker_execution(str(run.id)):
            result = await lease.runnable.ainvoke(
                {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
            )
        replies = [
            json.loads(str(m.content)) for m in result["messages"] if isinstance(m, ToolMessage)
        ]
        assert replies[0]["status"] == "accepted"
        assert replies[1]["result"] == "조사 결과 123"
        assert replies[2]["status"] == "already_returned" and "result" not in replies[2]
        assert sum("조사 결과 123" in text for text in observed) == 1
        from app.team.replay import recovery_results

        assert await recovery_results(db, fence) == {"launch", "collect", "again"}
    finally:
        await registry.terminalize(seed.run_id)


@pytest.mark.parametrize("dynamic", [False, True])
async def test_required_roundtrip(concurrent_sqlite_sessions, db, tmp_path, monkeypatch, dynamic):
    import asyncio
    import re

    from sqlalchemy import select

    from app.models.team import Message, Split, SplitAttempt
    from app.team.split import child_scope

    registry, seed, prepare = await prepare_team(db, tmp_path, monkeypatch)
    role = "temporary-researcher" if dynamic else seed.child_name
    seen = []

    def step(self, messages, *args, **kwargs):
        last = messages[-1]
        child = child_scope.get()
        content = str(last.content)
        seen.append((bool(child), content[:50]))
        tools = [m for m in messages if isinstance(m, ToolMessage)]

        def respond(message):
            return ChatResult(generations=[ChatGeneration(message=message)])

        if child:
            if not tools:
                return respond(call("list_teammates", "team"))
            if tools[-1].name == "list_teammates":
                parent = json.loads(str(tools[-1].content))[0]
                return respond(
                    call(
                        "send_team_message",
                        "ask",
                        kind="question",
                        to=parent["id"],
                        text="어느 지역인가요?",
                        required=True,
                    )
                )
            assert "서울 조사" in content, seen
            return respond(AIMessage("지역 확인 완료", id="after-reply"))
        if not tools:
            return respond(
                call("start_team_task", "begin", description="지역 확인", subagent_type=role)
            )
        key = json.loads(str(tools[0].content))["task_id"]
        if "어느 지역인가요?" in content:
            qid = re.search(r"question_id[^0-9a-f]+([0-9a-f-]{36})", content)
            assert qid, content
            return respond(
                call("reply_team_message", "answer", question_id=qid.group(1), text="서울 조사")
            )
        assert "error" not in content, seen
        if "지역 확인 완료" in content:
            return respond(AIMessage("done"))
        assert len(tools) < 5, seen
        return respond(call("wait_team_task", f"get-{len(tools)}", task_id=key))

    monkeypatch.setattr(kit.GuardedScriptedModel, "_generate", step)
    scripts = {name: [AIMessage("unused")] for name in (seed.root_model, seed.child_model)}
    lease, _ = await adapter.materialize(seed, prepare, scripts)
    try:
        assert prepare.execution_cfg
        run = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
        fence = fence_for_run(run).with_config(prepare.execution_cfg)
        await db.commit()
        with run_fence_scope(fence), post_marker_execution(str(run.id)):
            async with asyncio.timeout(15):
                await lease.runnable.ainvoke(
                    {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
                )
        split = (await db.scalars(select(Split))).one()
        attempt = (await db.scalars(select(SplitAttempt))).one()
        assert split.state == "returned" and attempt.checkpoint
        assert (split.child_agent_id is None) == dynamic
        rows = (await db.scalars(select(Message).order_by(Message.sequence))).all()
        assert [r.kind for r in rows] == ["question", "reply"]
        assert all(r.state == "consumed" and r.read_at and r.consuming_checkpoint for r in rows)
        assert rows[0].sender_id == rows[1].recipient_id
        assert rows[0].consuming_checkpoint != rows[1].consuming_checkpoint
    finally:
        await registry.terminalize(seed.run_id)


async def test_one_slot_mixed_peers(concurrent_sqlite_sessions, db, tmp_path, monkeypatch):
    await mixed_peers(db, tmp_path, monkeypatch)


async def mixed_peers(db, tmp_path, monkeypatch):
    import asyncio
    import re

    from sqlalchemy import select

    from app.feature_settings import ASYNC_MAX_CONCURRENT, effective_limit
    from app.models.team import Message, Split, Task
    from app.services.independent_job_runs import split_count
    from app.team.split import TEMP, child_scope

    registry, seed, prepare = await prepare_team(db, tmp_path, monkeypatch)
    ctx = seed.graph.context
    org = await db.get_one(Organization, ctx.org_id)
    org.settings = {
        **org.settings,
        "features": {**org.settings["features"], ASYNC_MAX_CONCURRENT: "1"},
    }
    await db.commit()
    assert await effective_limit(db, ASYNC_MAX_CONCURRENT, ctx) == 1
    steps = []
    keys = []
    gate = asyncio.Event()
    original = kit.GuardedScriptedModel._agenerate

    async def before(self, messages, *args, **kwargs):
        item = child_scope.get()
        if item and item.tool_call_id == "first":
            await gate.wait()
        return await original(self, messages, *args, **kwargs)

    def step(self, messages, *args, **kwargs):
        item = child_scope.get()
        content = str(messages[-1].content)
        tools = [m for m in messages if isinstance(m, ToolMessage)]

        def emit(m):
            return ChatResult(generations=[ChatGeneration(message=m)])

        if item:
            key = item.tool_call_id
            steps.append(key)
            if key == "first":
                if not tools:
                    return emit(call("list_teammates", "people"))
                if tools[-1].name == "list_teammates":
                    targets = json.loads(str(tools[-1].content))
                    assert keys[1] in {t["id"] for t in targets}
                    return emit(
                        call(
                            "send_team_message",
                            "question",
                            kind="question",
                            text="확인 요청",
                            to=keys[1],
                            required=True,
                        )
                    )
                assert "둘째 답변" in content
            if key == "second" and not tools:
                assert "확인 요청" in content
                match = re.search(r"question_id[^0-9a-f]+([0-9a-f-]{36})", content)
                assert match
                return emit(
                    call(
                        "reply_team_message", "answer", question_id=match.group(1), text="둘째 답변"
                    )
                )
            if key == "third":
                assert "확인 요청" not in content and "둘째 답변" not in content
            return emit(AIMessage("ok-" + key, id="done-" + key))
        if tools and tools[-1].name == "start_team_task":
            keys.append(json.loads(content)["task_id"])
        if len(keys) < 3:
            i = len(keys)
            return emit(
                call(
                    "start_team_task",
                    ["first", "second", "third"][i],
                    description="분석 " + str(i),
                    subagent_type=TEMP if i < 2 else seed.child_name,
                )
            )
        gate.set()
        i = len(tools) - 3
        if i < 3:
            return emit(call("wait_team_task", f"get-{i}", task_id=keys[i]))
        return emit(AIMessage("finished"))

    monkeypatch.setattr(kit.GuardedScriptedModel, "_agenerate", before)
    monkeypatch.setattr(kit.GuardedScriptedModel, "_generate", step)
    scripts = {name: [AIMessage("unused")] for name in (seed.root_model, seed.child_model)}
    lease, _ = await adapter.materialize(seed, prepare, scripts)
    try:
        assert prepare.execution_cfg
        run = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
        fence = fence_for_run(run).with_config(prepare.execution_cfg)
        await db.commit()
        with run_fence_scope(fence), post_marker_execution(str(run.id)):
            async with asyncio.timeout(30):
                result = await lease.runnable.ainvoke(
                    {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
                )
        replies = [
            json.loads(str(m.content))
            for m in result["messages"]
            if isinstance(m, ToolMessage) and m.name == "wait_team_task"
        ]
        assert [m.get("result") for m in replies] == ["ok-first", "ok-second", "ok-third"], (
            steps,
            replies,
        )
        assert steps.index("second") < len(steps) - 1 - steps[::-1].index("first")
        assert len(set(keys)) == 3
        tasks = list(await db.scalars(select(Task).order_by(Task.number)))
        assert [t.mode for t in tasks] == ["root", "dynamic", "dynamic", "delegated"]
        assert await split_count(db, run.conversation_id, ctx, working=False) == 0
        assert set(await db.scalars(select(Split.state))) == {"returned"}
        rows = list(await db.scalars(select(Message).order_by(Message.sequence)))
        assert [str(m.recipient_id) for m in rows] == [keys[1], keys[0]]
        assert all(m.read_at for m in rows)
    finally:
        gate.set()
        await registry.terminalize(seed.run_id)


@pytest.mark.parametrize("dynamic", [True, False])
async def test_handoff_after_child_commit(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch, dynamic
):
    from dataclasses import replace

    from sqlalchemy import select

    from app.agent_runtime.prepared_run_registry import PreparedRunLeaseError
    from app.chat_recovery.fence import RunOwnershipLost, claim_run_owner
    from app.models.team import Split, SplitAttempt
    from app.services.execution_contract.identity import ContractError
    from app.team import split
    from app.team.lease import current_lease
    from app.team.runtime import runtime_session

    class LostWorker(Exception):
        pass

    registry, seed, prepare = await prepare_team(db, tmp_path, monkeypatch)
    calls = []

    def step(self, messages, *args, **kwargs):
        last = messages[-1]
        if split.child_scope.get():
            calls.append("child")
            out = AIMessage("단일 결과", id="single")
        elif isinstance(last, ToolMessage):
            out = call(
                "wait_team_task", "collect", task_id=json.loads(str(last.content))["task_id"]
            )
        else:
            out = call(
                "start_team_task",
                "launch",
                subagent_type=split.TEMP if dynamic else seed.child_name,
                description="조사",
            )
        return ChatResult(generations=[ChatGeneration(message=out)])

    monkeypatch.setattr(kit.GuardedScriptedModel, "_generate", step)
    lease, _ = await adapter.materialize(
        seed, prepare, {name: [AIMessage("unused")] for name in (seed.root_model, seed.child_model)}
    )
    assert prepare.execution_cfg
    run = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
    old = fence_for_run(run).with_config(prepare.execution_cfg)
    await db.commit()

    async def stop(*args, **kwargs):
        raise LostWorker

    with monkeypatch.context() as patch:
        patch.setattr(split, "collect", stop)
        with run_fence_scope(old), post_marker_execution(str(run.id)), pytest.raises(LostWorker):
            await lease.runnable.ainvoke(
                {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
            )
    await registry.terminalize(seed.run_id)
    row = (await db.scalars(select(Split))).one()
    assert row.state == "done" and row.result == "단일 결과"
    key = row.id
    group = row.team_id
    run = await db.get_one(
        ConversationRun, seed.run_id, populate_existing=True, with_for_update=True
    )
    fence = claim_run_owner(run, "replacement").with_config(prepare.execution_cfg)
    await db.commit()
    # The replacement registry supplies a fresh token. No provider or old
    # executable is used in this post-commit recovery test.
    replacement = kit.fresh_registry(monkeypatch)
    renewed = replace(
        lease,
        token=replacement.reserve(lease.binding),
        runnable=None,
        child_runnables={},
        secret_values=frozenset(),
        close=None,
    )
    await replacement.stage(renewed)
    replacement.activate(seed.run_id, token=renewed.token, digest=renewed.digest)
    token = current_lease.set(renewed)
    try:
        with run_fence_scope(fence):
            with pytest.raises(PreparedRunLeaseError):
                await split.locked(db, old, group, key, lease)
            with pytest.raises(RunOwnershipLost):
                await split.locked(db, old, group, key, renewed)
            await db.rollback()
            session = await runtime_session(db, fence)
            assert session
            item = await db.get_one(Split, key)
            item.result = "변조"
            await db.flush()
            with pytest.raises(ContractError):
                await split.collect(db, session, "collect", key)
            await db.rollback()
            result = await split.collect(db, session, "collect", key)
            assert result["result"] == "단일 결과"
            await db.commit()
            assert (await split.collect(db, session, "duplicate", key))[
                "status"
            ] == "already_returned"
            attempts = list(
                await db.scalars(select(SplitAttempt).order_by(SplitAttempt.generation))
            )
            assert [a.state for a in attempts] == ["revoked", "finished"]
            assert attempts[0].checkpoint == attempts[1].checkpoint
            assert attempts[0].lease_digest != attempts[1].lease_digest
            assert calls == ["child"]
    finally:
        current_lease.reset(token)
        await replacement.terminalize(seed.run_id)
