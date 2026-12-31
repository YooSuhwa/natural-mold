import json
from contextlib import nullcontext
from decimal import Decimal
from functools import wraps

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import select

from app.agent_runtime.e2e_scripted_model import plain_tool_results
from app.agent_runtime.run_error_codes import protected_stream_error, run_error_code
from app.agent_runtime.runtime_hydration_guard import post_marker_execution
from app.chat_recovery.fence import fence_for_run, run_fence_scope
from app.config import settings
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.model import Model
from app.models.organization import Organization
from app.models.team import Delivery, Message
from app.services.conversation_run_state import transition_run
from app.team.settings import TeamPolicy, save_policy
from tests.authz import prepared_adapter_testkit as adapter
from tests.authz import prepared_materialization_testkit as kit
from tests.feature_setting_helpers import enable_child_instructions


def call(tool, key, **args):
    return AIMessage("", tool_calls=[{"id": key, "name": tool, "args": args}])


async def prepare_team(db, tmp_path, monkeypatch, *, mcp=False, defaults=None):
    kit.meter_scripted_team(monkeypatch)
    registry = kit.fresh_registry(monkeypatch)
    adapter.patch_keys(monkeypatch)
    if not defaults:
        enable_child_instructions(monkeypatch, True)
        monkeypatch.setattr(settings, "team_messaging_enabled", True)
        monkeypatch.setattr(settings, "team_split_enabled", True)
        monkeypatch.setattr(settings, "team_messaging_budget", Decimal(100))
    seed = await adapter.seed(db, admit_chat=True)
    from sqlalchemy import delete

    if not mcp:
        await db.execute(delete(adapter.AgentMcpToolLink).filter_by(agent_id=seed.graph.agent_id))
    ctx = seed.graph.context
    org = await db.get_one(Organization, ctx.org_id)
    if defaults:
        from app.models.organization import Tenant

        tenant = await db.get_one(Tenant, ctx.tenant_id)
        tenant.settings = (
            {"feature_defaults": "legacy"} if defaults == "legacy" else {"kind": defaults}
        )
        org.settings = {}
    else:
        org.settings = {
            **(org.settings or {}),
            "features": {"agents.team_parent": True, "agents.team_peer": True},
        }
    for i, aid in enumerate((seed.graph.agent_id, seed.child_agent_id), 1):
        agent = await db.get_one(Agent, aid)
        model = await db.get_one(Model, agent.model_id)
        model.context_window, model.max_output_tokens = 1000, 100
        model.cost_per_input_token = model.cost_per_output_token = Decimal(i) / 100
        if defaults:
            model.cost_per_input_token = model.cost_per_output_token = Decimal("0.00001")
        else:
            await save_policy(
                db, ctx, aid, TeamPolicy(revision=0, team_parent=True, team_peer=True)
            )
    await db.commit()
    return registry, seed, adapter.resolver(seed, tmp_path)


@pytest.mark.parametrize("dynamic", [False, True], ids=["registered", "temporary"])
async def test_only_a_temporary_researcher_is_asked_again_for_an_empty_answer(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch, dynamic
):
    _, seed, prepare = await prepare_team(db, tmp_path, monkeypatch)
    answers = [AIMessage("", id="empty"), AIMessage("조사 결과 123", id="second")]
    generate, asked = kit.GuardedScriptedModel._generate, []

    def step(self, messages, *args, **kwargs):
        last = plain_tool_results(messages)[-1]
        if str(last.content) == "시장 조사":
            asked.append(answers[len(asked)])
            return ChatResult(generations=[ChatGeneration(message=asked[-1])])
        out = generate(self, messages, *args, **kwargs)
        if isinstance(last, ToolMessage) and last.name == "start_team_task":
            task = json.loads(str(last.content))["task_id"]
            out.generations[0].message = call("wait_team_task", "collect", task_id=task)
        return out

    monkeypatch.setattr(kit.GuardedScriptedModel, "_generate", step)
    role = "temporary-researcher" if dynamic else seed.child_name
    start = call("start_team_task", "launch", subagent_type=role, description="시장 조사")
    scripts = {
        seed.root_model: [start, AIMessage("accepted"), AIMessage("done")],
        seed.child_model: [AIMessage("unused")],
    }
    lease, _ = await adapter.materialize(seed, prepare, scripts)
    assert prepare.execution_cfg
    run = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
    fence = fence_for_run(run).with_config(prepare.execution_cfg)
    await db.commit()
    with run_fence_scope(fence), post_marker_execution(str(run.id)):
        result = await lease.runnable.ainvoke(
            {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
        )
    assert len(asked) == (2 if dynamic else 1)
    collected = next(
        json.loads(str(m.content))
        for m in result["messages"]
        if isinstance(m, ToolMessage) and m.tool_call_id == "collect"
    )
    assert (collected.get("result") == "조사 결과 123") is dynamic


@pytest.mark.parametrize("malformed", [False, True])
@pytest.mark.parametrize("dynamic", [False, True])
async def test_split_returns_once(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch, dynamic, malformed
):
    registry, seed, prepare = await prepare_team(db, tmp_path, monkeypatch)
    role = "temporary-researcher" if dynamic else seed.child_name
    observed = []
    generate = kit.GuardedScriptedModel._generate

    def step(self, messages, *args, **kwargs):
        messages = plain_tool_results(messages)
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
            if malformed:
                out.generations[0].message = call("wait_team_task", "truncated", task_id=mid[:-4])
            else:
                out.generations[0].message = call("wait_team_task", "collect", task_id=mid)
        elif isinstance(last, ToolMessage) and last.tool_call_id == "truncated":
            assert last.status == "error"
            assert json.loads(str(last.content))["error"] == "invalid_team_arguments"
            start = next(
                m for m in messages if isinstance(m, ToolMessage) and m.tool_call_id == "launch"
            )
            mid = json.loads(str(start.content))["task_id"]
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
            *([AIMessage("retry")] if malformed else []),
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
        if malformed:
            from app.models.conversation_run import ConversationRunToolReceipt

            assert await db.get(ConversationRunToolReceipt, (fence.run_id, "truncated")) is None
            assert len(replies) == 4
            assert replies.pop(1)["error"] == "invalid_team_arguments"
        assert replies[1]["result"] == "조사 결과 123"
        assert replies[2]["status"] == "already_returned" and "result" not in replies[2]
        assert sum("조사 결과 123" in text for text in observed) == 1
        from app.team.replay import recovery_results

        assert await recovery_results(db, fence) == {"launch", "collect", "again"}
        from app.agent_runtime.conversation_checkpointer import require_conversation_thread
        from app.chat_recovery.fence import ExecutionPermissionChanged
        from app.exceptions import AppError
        from app.team.context import can_read_thread, require_current_context

        ctx = seed.graph.context
        await db.rollback()
        assert not await can_read_thread(db, ctx, fence.conversation_id, public=True)
        await require_conversation_thread(db, str(fence.conversation_id), ctx)
        await db.commit()
        from app.agent_runtime.conversation_checkpointer import loaded_conversation_checkpointer
        from app.models.conversation import Conversation
        from app.services.conversation_pinned_summary_service import (
            PinSummaryTarget,
            SummarySource,
            get_summary,
            pin_summary,
        )

        row = await db.get_one(Conversation, fence.conversation_id, populate_existing=True)
        source = SummarySource("child-derived", "assistant", "조사 결과 123", "team-checkpoint")
        target = PinSummaryTarget(row.id, ctx, source.message_id, (source,))
        await pin_summary(db, target)
        await db.commit()
        assert await get_summary(db, row.id, ctx)
        await db.commit()
        from httpx import ASGITransport, AsyncClient

        from app.routers import conversation_pinned_summaries
        from tests.test_conversation_pinned_summaries_router import _CheckpointSource, _isolated_app

        selected = f"lc-run-{fence.run_id}"
        record = _CheckpointSource("team-checkpoint", [AIMessage(id=selected, content=source.text)])
        monkeypatch.setattr(conversation_pinned_summaries, "get_checkpointer", lambda: record)
        app = _isolated_app(db, [seed.user])
        path = f"/api/conversations/{fence.conversation_id}/pinned-summary"
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            saved = await client.put(path, json={"message_id": selected})
            assert saved.status_code == 200
            assert (await client.get(path)).status_code == 200
        await db.commit()
        agent = seed.graph.agent_id if dynamic else seed.child_agent_id
        await save_policy(db, ctx, agent, TeamPolicy(revision=1, team_parent=False, team_peer=True))
        await db.commit()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get(path)).status_code == 404
            denied = await client.put(path, json={"message_id": selected})
            assert denied.status_code == 404 and source.text not in denied.text
        await db.commit()
        with pytest.raises(ExecutionPermissionChanged):
            await require_current_context(db, fence)
        with pytest.raises(AppError):
            await require_conversation_thread(db, str(fence.conversation_id), ctx)
        assert not await recovery_results(db, fence)
        with pytest.raises(AppError):
            await get_summary(db, row.id, ctx)
        with pytest.raises(AppError):
            await pin_summary(db, target)
        with pytest.raises(AppError):
            await loaded_conversation_checkpointer(row, ctx, db=None, saver=lambda: object())
        from app.services.ag_ui_snapshot import load_ag_ui_snapshot
        from app.services.conversation_history_content import read_purged_history_content

        with pytest.raises(AppError) as snapshot_error:
            await load_ag_ui_snapshot(db, row, ctx)
        with pytest.raises(AppError) as history_error:
            await read_purged_history_content(db, row)
        assert snapshot_error.value.status == history_error.value.status == 404
    finally:
        await registry.terminalize(seed.run_id)


@pytest.mark.parametrize(
    ("dynamic", "decision"),
    [(False, None), (True, None), (False, "stop"), (True, "stop"), (True, "answer")],
)
@pytest.mark.parametrize("defaults", [None, "personal", "company"])
async def test_required_roundtrip(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch, dynamic, decision, defaults
):
    await required_roundtrip(db, tmp_path, monkeypatch, dynamic, decision, defaults)


@pytest.mark.parametrize("decision", [None, "answer"])
async def test_intermediate_lookup_preserves_consumed_answer(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch, decision
):
    await required_roundtrip(db, tmp_path, monkeypatch, False, decision, "personal", lookup=True)


async def test_checkpoint_reader_never_waits_holding_the_run_lock(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch
):
    from contextlib import asynccontextmanager
    from contextvars import ContextVar

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.agent_runtime import delegated_child_checkpoint as saving
    from app.team import live

    sessions = live.open_run_session
    read = saving.checkpoint_messages
    current: ContextVar[AsyncSession | None] = ContextVar("current_session", default=None)
    observations = []

    @asynccontextmanager
    async def track(fence):
        async with sessions(fence) as transaction:
            token = current.set(transaction)
            try:
                yield transaction
            finally:
                current.reset(token)

    async def observe(saver, saved):
        transaction = current.get()
        observations.append(transaction is not None and transaction.in_transaction())
        return await read(saver, saved)

    monkeypatch.setattr(live, "open_run_session", track)
    monkeypatch.setattr(saving, "checkpoint_messages", observe)
    await required_roundtrip(db, tmp_path, monkeypatch, False, None, "personal")
    assert observations == [False, False]


@pytest.mark.parametrize("dynamic", [False, True], ids=["registered", "temporary"])
@pytest.mark.parametrize("answer", ["kept", "thrown away"])
async def test_a_run_that_ends_records_what_the_split_helper_read(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch, answer, dynamic
):
    """The worker died between the answer of the helper and the record of what it had read."""
    await required_roundtrip(db, tmp_path, monkeypatch, dynamic, None, "personal")
    reply = (await db.scalars(select(Message).filter_by(kind="reply"))).one()
    receipt = (await db.scalars(select(Delivery).filter_by(message_id=reply.id))).one()
    run_id = reply.consuming_run_id
    reply.state, reply.read_at, reply.consuming_checkpoint = "inflight", None, None
    if answer == "thrown away":
        reply.model_output_id = "another"
    receipt.state, receipt.active = "dispatched", True
    await db.commit()

    run = await db.get_one(ConversationRun, run_id, populate_existing=True)
    await transition_run(db, run, "completed")
    await db.commit()

    await db.refresh(reply)
    if answer == "kept":
        assert reply.state == "consumed" and reply.read_at and reply.consuming_checkpoint
    else:
        assert (reply.state, reply.consuming_run_id) == ("review", None)


async def test_directory_and_glob_before_required_question(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch
):
    await required_roundtrip(db, tmp_path, monkeypatch, False, None, "personal", directory=True)


@pytest.mark.parametrize("instead", [["text"], ["other tool"], ["text", "text"]])
async def test_an_answer_without_the_required_wait_is_asked_once_more(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch, instead
):
    await required_roundtrip(
        db, tmp_path, monkeypatch, False, "answer", "personal", instead=instead
    )


async def required_roundtrip(
    db,
    tmp_path,
    monkeypatch,
    dynamic,
    decision,
    defaults,
    *,
    lookup=False,
    directory=False,
    instead=(),
):
    import asyncio
    import re
    from contextvars import copy_context

    from sqlalchemy import select

    from app.models.team import Message, Split, SplitAttempt
    from app.team.split import child_scope

    registry, seed, prepare = await prepare_team(db, tmp_path, monkeypatch, defaults=defaults)
    if lookup:
        from app.services.execution_contract.identity import ContractError
        from app.team import access, live

        restore = live.restore_inputs

        async def check_revocation(db, ctx, team, receiver, history, without=frozenset()):
            if completed == ["verify"] and child_scope.get():
                consumer = asyncio.current_task()

                class RevokedForConsumer:
                    def __getattr__(self, name: str) -> object:
                        if (
                            name == "inbox_agent_sources_enabled"
                            and asyncio.current_task() is consumer
                        ):
                            return False
                        return getattr(settings, name)

                with monkeypatch.context() as patch:
                    patch.setattr(access, "settings", RevokedForConsumer())
                    with pytest.raises(ContractError):
                        await restore(db, ctx, team, receiver, history, without)
                    assert not any(history.values())
                completed.append("denied")
            await restore(db, ctx, team, receiver, history, without)

        monkeypatch.setattr(live, "restore_inputs", check_revocation)
    completed = []
    answers = []
    role = "temporary-researcher" if dynamic else seed.child_name
    seen = []
    waits = []
    original_bind = kit.GuardedScriptedModel.bind_tools

    def bind(self, tools, **kwargs):
        return original_bind(self, tools, **kwargs).bind(
            tool_choice=kwargs.get("tool_choice"),
            offered_tools={tool.name for tool in tools},
        )

    monkeypatch.setattr(kit.GuardedScriptedModel, "bind_tools", bind)

    def step(self, messages, *args, **kwargs):
        messages = plain_tool_results(messages)
        last = messages[-1]
        child = child_scope.get()
        content = str(last.content)
        seen.append((bool(child), content[:50]))
        tools = [m for m in messages if isinstance(m, ToolMessage)]

        def respond(message):
            return ChatResult(generations=[ChatGeneration(message=message)])

        if child:
            if not tools:
                listing = call("list_teammates", "team")
                if directory:
                    listing.tool_calls.extend(call("glob", "files", pattern="*").tool_calls)
                return respond(listing)
            if tools[-1].tool_call_id == "verify":
                assert lookup and "서울 조사" not in content
                prior = [m for m in messages if "서울 조사" in str(m.content)]
                assert len(prior) == 1 and prior[0].type == "human"
                assert messages.index(prior[0]) < len(messages) - 2
                assert [prior[0].content] == answers
                return respond(AIMessage("지역 확인 완료", id="after-lookup"))
            if tools[-1].name in ("list_teammates", "glob"):
                if directory:
                    assert {t.tool_call_id for t in tools} == {"team", "files"}
                parent = json.loads(
                    str(next(t for t in tools if t.name == "list_teammates").content)
                )[0]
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
            receipt = json.loads(str(tools[-1].content))
            assert receipt["message_id"] == receipt["question_id"]
            assert "final text" in receipt["on_answer"]
            if lookup:
                answers.append(content)
                completed.append("verify")
                return respond(call("list_teammates", "verify"))
            return respond(AIMessage("지역 확인 완료", id="after-reply"))
        if not tools:
            return respond(
                call("start_team_task", "begin", description="지역 확인", subagent_type=role)
            )
        key = json.loads(str(tools[0].content))["task_id"]
        if "어느 지역인가요?" in content:
            qid = re.search(r"question_id[^0-9a-f]+([0-9a-f-]{36})", content)
            assert qid, content
            if decision:
                return respond(
                    call(
                        "request_user_decision",
                        "escalate",
                        question_id=qid.group(1),
                        reason="조사 지역을 정해 주세요.",
                    )
                )
            return respond(
                call("reply_team_message", "answer", question_id=qid.group(1), text="서울 조사")
            )
        if tools[-1].name == "request_user_decision":
            assert kwargs["tool_choice"] == "wait_team_task"
            instruction = json.loads(str(tools[-1].content))
            assert instruction["task_id"] == key
            assert instruction["next_tool"] == "wait_team_task"
            system = str(messages[0].content)
            waits.append((kwargs["offered_tools"], key in system, system))
            if len(waits) <= len(instead):
                if instead[len(waits) - 1] == "other tool":
                    return respond(call("list_teammates", "looked-around"))
                return respond(AIMessage("사용자에게 확인을 요청했습니다."))
        if decision == "stop" and tools[-1].name == "wait_team_task":
            told = json.loads(content)
            assert told["task_id"] == key and told["status"] == "stopped", told
            return respond(AIMessage("stopped"))
        assert "error" not in content, seen
        if "지역 확인 완료" in content:
            assert kwargs["tool_choice"] is None
            return respond(AIMessage("done"))
        assert len(tools) < 5, seen
        return respond(call("wait_team_task", f"get-{len(tools)}", task_id=key))

    original = kit.GuardedScriptedModel._agenerate

    milestones = {
        "ask": "send_team_message",
        **({"escalate": "request_user_decision"} if decision else {"answer": "reply_team_message"}),
    }

    @wraps(original)
    async def apply_decision(self, messages, *args, **kwargs):
        from app.services.independent_job_runs import split_count
        from app.team.history import Choice, decide

        last = messages[-1]
        referred = isinstance(last, ToolMessage) and last.name == "request_user_decision"
        if decision and referred and not waits:
            q = (await db.scalars(select(Message))).one()
            assert q.decision == "user"
            assert await split_count(db, fence.conversation_id, fence.tenant, working=True) == 0
            assert await split_count(db, fence.conversation_id, fence.tenant, working=False) == 1
            choice = Choice(
                action=decision,
                version=q.version,
                text="서울 조사" if decision == "answer" else "",
            )
            await asyncio.create_task(
                decide(db, fence.tenant, fence.conversation_id, q.team_id, q.id, choice),
                context=user_context,
            )
            await db.commit()
        result = await original(self, messages, *args, **kwargs)
        message = result.generations[0].message
        assert isinstance(message, AIMessage)
        for tool in message.tool_calls:
            if tool["name"] in {"send_team_message", "request_user_decision", "reply_team_message"}:
                assert tool["id"]
                expected = milestones.pop(tool["id"])
                assert expected == tool["name"]
                deadline.reschedule(asyncio.get_running_loop().time() + 60)
        if lookup and completed == ["verify"] and child_scope.get():
            assert message.tool_calls[0]["id"] == "verify"
            deadline.reschedule(asyncio.get_running_loop().time() + 60)
        return result

    monkeypatch.setattr(kit.GuardedScriptedModel, "_agenerate", apply_decision)
    monkeypatch.setattr(kit.GuardedScriptedModel, "_generate", step)
    scripts = {name: [AIMessage("unused")] for name in (seed.root_model, seed.child_model)}
    lease, _ = await adapter.materialize(seed, prepare, scripts)
    try:
        assert prepare.execution_cfg
        run = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
        fence = fence_for_run(run).with_config(prepare.execution_cfg)
        await db.commit()
        user_context = copy_context()
        with (
            run_fence_scope(fence),
            post_marker_execution(str(run.id)),
            pytest.raises(RuntimeError) if len(instead) > 1 else nullcontext() as failure,
        ):
            async with asyncio.timeout(60) as deadline:
                await lease.runnable.ainvoke(
                    {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
                )
        assert not milestones
        if instead:
            (everything, told, instructions), (only, told_again, system) = waits
            assert "start_team_task" in everything and not told
            assert only == {"wait_team_task"} and told_again
            assert instructions and system.startswith(instructions)
        if failure:
            assert run_error_code(failure.value, "stream_error") == "team_wait_skipped"
            in_protected_chat = protected_stream_error(failure.value)
            assert run_error_code(in_protected_chat, "stream_error") == "team_wait_skipped"
            return
        split = (await db.scalars(select(Split))).one()
        attempt = (await db.scalars(select(SplitAttempt))).one()
        if decision == "stop":
            assert split.state == "cancelled" and attempt.state == "revoked" and not split.result
            assert len([c for c, _ in seen if c]) == 2
            return
        assert split.state == "returned" and attempt.checkpoint
        assert (split.child_agent_id is None) == dynamic
        rows = (await db.scalars(select(Message).order_by(Message.sequence))).all()
        assert [r.kind for r in rows] == ["question", "decision" if decision else "reply"]
        assert all(r.state == "consumed" and r.read_at and r.consuming_checkpoint for r in rows)
        from app.models.spend_event import SpendEvent

        assert rows[0].model_event_id != rows[1].model_event_id
        for row in rows:
            receipt = await db.get_one(SpendEvent, (fence.tenant.tenant_id, row.model_event_id))
            assert (receipt.tokens_in, receipt.tokens_out) == (3, 2)
        assert rows[0].sender_id == rows[1].recipient_id
        assert rows[0].consuming_checkpoint != rows[1].consuming_checkpoint
        if lookup:
            assert completed == ["verify", "denied"]
    finally:
        await registry.terminalize(seed.run_id)


async def test_one_slot_mixed_peers(concurrent_sqlite_sessions, db, tmp_path, monkeypatch):
    await mixed_peers(db, tmp_path, monkeypatch)


async def test_cancel_before_peer_reply_commit(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch
):
    await mixed_peers(db, tmp_path, monkeypatch, late=True)


async def mixed_peers(db, tmp_path, monkeypatch, *, late=False):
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

    @wraps(original)
    async def before(self, messages, *args, **kwargs):
        item = child_scope.get()
        if item and item.tool_call_id == "first":
            await gate.wait()
        return await original(self, messages, *args, **kwargs)

    def step(self, messages, *args, **kwargs):
        messages = plain_tool_results(messages)
        item = child_scope.get()
        content = str(messages[-1].content)
        tools = [m for m in messages if isinstance(m, ToolMessage)]

        def emit(m):
            m.usage_metadata = {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}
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
                    subagent_type=seed.child_name if i == (0 if late else 2) else TEMP,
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
        from contextvars import copy_context

        user_context = copy_context()
        with run_fence_scope(fence), post_marker_execution(str(run.id)):
            from app.agent_runtime.spend_callback import capture_spend

            charges = {}
            config = capture_spend(dict(lease.config), prepare.execution_cfg, charges)
            async with asyncio.timeout(120), asyncio.TaskGroup() as group:
                if late:
                    from tests.test_team_reply_barrier import cancel_when_acknowledged

                    group.create_task(
                        cancel_when_acknowledged(db, fence, tmp_path, monkeypatch, gate),
                        context=user_context,
                    )
                result = await lease.runnable.ainvoke(
                    {"messages": list(lease.messages)}, config, durability="sync"
                )
        replies = [
            json.loads(str(m.content))
            for m in result["messages"]
            if isinstance(m, ToolMessage) and m.name == "wait_team_task"
        ]
        if late:
            assert [m.get("result") for m in replies] == [None, "ok-second", "ok-third"], replies
            assert [m.get("status") for m in replies] == ["stopped", "completed", "completed"]
            assert steps.count("first") == 2
            assert steps.count("second") == 2 and steps.count("third") == 1
            assert len(charges["_model_charges"]) == len(steps) + 7
            assert await split_count(db, run.conversation_id, ctx, working=False) == 0
            entries = list(
                await db.scalars(
                    select(Split).filter_by(run_id=run.id).execution_options(populate_existing=True)
                )
            )
            assert sorted(e.state for e in entries) == ["cancelled", "returned", "returned"]
            question = (
                await db.scalars(
                    select(Message)
                    .filter_by(source_run_id=fence.run_id)
                    .execution_options(populate_existing=True)
                )
            ).one()
            assert question.decision == "canceled"
            return
        assert [m.get("result") for m in replies] == ["ok-first", "ok-second", "ok-third"], (
            steps,
            replies,
        )
        assert steps.index("second") < len(steps) - 1 - steps[::-1].index("first")
        assert len(set(keys)) == 3
        tasks = list(
            await db.scalars(
                select(Task).filter_by(conversation_id=run.conversation_id).order_by(Task.number)
            )
        )
        assert [t.mode for t in tasks] == ["root", "dynamic", "dynamic", "delegated"]
        assert await split_count(db, run.conversation_id, ctx, working=False) == 0
        assert set(await db.scalars(select(Split.state).filter_by(run_id=run.id))) == {"returned"}
        rows = list(
            await db.scalars(
                select(Message).filter_by(team_id=tasks[0].team_id).order_by(Message.sequence)
            )
        )
        assert [str(m.recipient_id) for m in rows] == [keys[1], keys[0]]
        assert all(m.read_at for m in rows)
        records = list(charges["_model_charges"].values())
        assert len(records) == len(steps) + 7
        for i, task in enumerate(tasks):
            same = [c for c in records if c.delegation_id == (task.delegation_id if i else None)]
            assert len(same) == [7, 3, 2, 1][i]
            actor = seed.child_agent_id if i == 3 else seed.graph.agent_id
            model = (await db.get_one(Agent, actor)).model_id
            assert all(
                c.model_id == model and c.actor_agent_id == (actor if i == 3 else None)
                for c in same
            )
            assert all(c.cost_usd == pytest.approx(0.1 if i == 3 else 0.05) for c in same)
        assert {row.model_event_id for row in rows} <= set(charges["_model_charges"])
    finally:
        gate.set()
        await registry.terminalize(seed.run_id)


async def run_team(db, monkeypatch, seed, prepare, step, while_child_thinks):
    """Run the scripted team: what each wait told the parent, by the id of its call."""
    import asyncio
    from contextvars import copy_context

    from app.team.split import child_scope

    original = kit.GuardedScriptedModel._agenerate

    @wraps(original)
    async def generate(self, messages, *args, **kwargs):
        if child := child_scope.get():
            await asyncio.create_task(while_child_thinks(child.tool_call_id), context=user_context)
        return await original(self, messages, *args, **kwargs)

    def answer(self, messages, *args, **kwargs):
        messages = plain_tool_results(messages)
        out = step(child_scope.get(), messages[-1])
        return ChatResult(generations=[ChatGeneration(message=out)])

    monkeypatch.setattr(kit.GuardedScriptedModel, "_agenerate", generate)
    monkeypatch.setattr(kit.GuardedScriptedModel, "_generate", answer)
    scripts = {name: [AIMessage("unused")] for name in (seed.root_model, seed.child_model)}
    lease, _ = await adapter.materialize(seed, prepare, scripts)
    assert prepare.execution_cfg
    run = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
    fence = fence_for_run(run).with_config(prepare.execution_cfg)
    await db.commit()
    user_context = copy_context()
    with run_fence_scope(fence), post_marker_execution(str(run.id)):
        async with asyncio.timeout(60):
            result = await lease.runnable.ainvoke(
                {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
            )
    return fence, {
        m.tool_call_id: json.loads(str(m.content))
        for m in result["messages"]
        if isinstance(m, ToolMessage) and m.name == "wait_team_task"
    }


async def stop_child(db, seed):
    from sqlalchemy import select

    from app.models.conversation_child_task import ConversationChildTask
    from app.services.child_tasks_api import cancel_child

    run = await db.get_one(ConversationRun, seed.run_id)
    child = (await db.scalars(select(ConversationChildTask))).one()
    stopped = await cancel_child(db, run.conversation_id, child.id, seed.graph.context)
    assert stopped.status == "cancelled"


@pytest.mark.parametrize("ended_by", [[], ["stop"], ["revoke"], ["revoke", "stop"]])
async def test_only_the_stop_of_the_user_is_reported_as_one(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch, ended_by
):
    from sqlalchemy import select

    from app.models.team import Split, Task
    from app.services.execution_contract.identity import ContractError
    from app.team.access import lock_team, resolve, stored_pins
    from app.team.replay import recovery_results
    from app.team.split_proof import verify_tool

    registry, seed, prepare = await prepare_team(db, tmp_path, monkeypatch)
    ctx = seed.graph.context

    async def end_child(_):
        for way in ended_by:
            if way == "revoke":
                policy = TeamPolicy(revision=1, team_parent=False, team_peer=True)
                await save_policy(db, ctx, seed.child_agent_id, policy)
                await db.commit()
            else:
                await stop_child(db, seed)

    def step(child, last):
        if child:
            return AIMessage("too late" if ended_by else "done")
        if not isinstance(last, ToolMessage):
            return call(
                "start_team_task", "start", subagent_type=seed.child_name, description="조사"
            )
        if last.name == "start_team_task":
            return call("wait_team_task", "wait", task_id=json.loads(str(last.content))["task_id"])
        return AIMessage("finished")

    try:
        fence, waits = await run_team(db, monkeypatch, seed, prepare, step, end_child)
        told = waits["wait"]
        row = (await db.scalars(select(Split).execution_options(populate_existing=True))).one()
        if ended_by == ["stop"]:
            assert told["status"] == "stopped" and not {"error", "result"} & told.keys(), told
            assert "Do not start it again" in told.get("instruction", ""), told
            assert "wait" in await recovery_results(db, fence)
        elif ended_by:
            assert told == {"error": "team_unavailable"}
        else:
            assert told["status"] == "completed"
            team = await lock_team(db, ctx, row.team_id)
            key = (await db.scalars(select(Task.id).filter_by(mode="root"))).one()
            root = await resolve(db, team, key, await stored_pins(db, ctx, team, key), "send")
            forged = {"task_id": str(row.id), "status": "stopped"}
            with pytest.raises(ContractError):
                await verify_tool(db, team, root, fence, "wait_team_task", "wait", forged)
            return
        assert row.state == "cancelled" and row.result is None
    finally:
        await registry.terminalize(seed.run_id)


async def test_a_task_that_ends_with_the_stopped_one_is_not_reported_as_stopped(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch
):
    """The asker waits for an answer from the task that the user stops, so it ends too."""
    import asyncio

    from sqlalchemy import select

    from app.models.team import Message
    from app.team.split import TEMP

    registry, seed, prepare = await prepare_team(db, tmp_path, monkeypatch)
    keys = []
    joined = asyncio.Event()

    async def ask_then_stop(child):
        if child == "asker":
            await joined.wait()
            return
        joined.set()
        while not (await db.scalars(select(Message).filter_by(kind="question"))).first():
            await db.commit()
            await asyncio.sleep(0.01)
        await stop_child(db, seed)

    def step(child, last):
        content = json.loads(str(last.content)) if isinstance(last, ToolMessage) else {}
        if child and child.tool_call_id == "asker" and not content:
            return call("list_teammates", "people")
        if child:
            assert isinstance(content, list), last
            (peer,) = [t["id"] for t in content if t["name"] != "Gateway agent"]
            question = {"kind": "question", "text": "확인 요청", "required": True}
            return call("send_team_message", "question", to=peer, **question)
        if last.name == "start_team_task":
            keys.append(content["task_id"])
        if len(keys) < 2:
            role = TEMP if keys else seed.child_name
            name = "asker" if keys else "answerer"
            return call("start_team_task", name, subagent_type=role, description="조사")
        if last.name == "start_team_task":
            return call("wait_team_task", "wait-answerer", task_id=keys[0])
        if last.tool_call_id == "wait-answerer":
            return call("wait_team_task", "wait-asker", task_id=keys[1])
        return AIMessage("finished")

    try:
        _, told = await run_team(db, monkeypatch, seed, prepare, step, ask_then_stop)
        assert told["wait-answerer"]["status"] == "stopped"
        assert told["wait-asker"] == {"error": "team_unavailable"}
    finally:
        await registry.terminalize(seed.run_id)


@pytest.mark.parametrize("dynamic", [True, False])
@pytest.mark.parametrize("boundary", ["ready", "dispatched", "finished"])
async def test_handoff_at_dispatch_boundaries(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch, dynamic, boundary
):
    await handoff(db, tmp_path, monkeypatch, dynamic, boundary)


async def handoff(db, tmp_path, monkeypatch, dynamic, boundary, *, reader=None, sessions=None):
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
        messages = plain_tool_results(messages)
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

    from asyncio import CancelledError

    original = split.authorize
    captured = []

    async def interrupt_send(item, child, description):
        captured.append((item, child, description))
        if boundary == "dispatched":
            assert await original(item, child, description)
        raise CancelledError

    with monkeypatch.context() as patch:
        if boundary != "finished":
            patch.setattr(split, "authorize", interrupt_send)
        patch.setattr(split, "collect", stop)
        with run_fence_scope(old), post_marker_execution(str(run.id)), pytest.raises(LostWorker):
            await lease.runnable.ainvoke(
                {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
            )
    await registry.terminalize(seed.run_id)
    row = (await db.scalars(select(Split).filter_by(run_id=seed.run_id))).one()
    assert row.state == {"ready": "queued", "dispatched": "running", "finished": "done"}[boundary]
    assert row.result == ("단일 결과" if boundary == "finished" else None)
    key = row.id
    group = row.team_id
    run = await db.get_one(
        ConversationRun, seed.run_id, populate_existing=True, with_for_update=True
    )
    fence = claim_run_owner(run, "replacement").with_config(prepare.execution_cfg)
    await db.commit()
    replacement = kit.fresh_registry(monkeypatch)
    renewed = replace(
        lease,
        token=replacement.reserve(lease.binding),
        runnable=None,
        checkpointer=reader or lease.checkpointer,
        child_runnables={},
        secret_values=frozenset(),
        close=None,
    )
    await replacement.stage(renewed)
    replacement.activate(seed.run_id, token=renewed.token, digest=renewed.digest)
    if sessions:
        from app.database import tenant_session

        db = tenant_session(fence.tenant, maker=sessions)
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
            with monkeypatch.context() as patch:
                patch.setattr(settings, "team_split_enabled", False)
                with pytest.raises(ContractError):
                    await split.locked(db, fence, group, key, renewed)
            if boundary != "finished":
                previous, child, description = captured[0]
                args = {"subagent_type": child.name, "description": description + "!"}
                dispatch = split.Dispatch(
                    {child.name: child}, {}, previous.namespace, previous.tool_call_id, args
                )
                scope = split.dispatch.set(dispatch)
                try:
                    with pytest.raises(ContractError):
                        await split.locked(db, fence, group, key, renewed)
                    assert not dispatch.launch
                    args["description"] = description
                    if boundary == "dispatched":
                        with pytest.raises(ContractError):
                            await split.locked(db, fence, group, key, renewed)
                        assert not dispatch.launch and not calls
                        await db.rollback()
                        actor = seed.graph.agent_id if dynamic else seed.child_agent_id
                        await save_policy(
                            db,
                            fence.tenant,
                            actor,
                            TeamPolicy(revision=1, team_parent=False, team_peer=True),
                        )
                        await db.commit()
                        assert (
                            await db.get_one(Split, key, populate_existing=True)
                        ).state == "cancelled"
                        assert (
                            await db.scalars(
                                select(SplitAttempt.state).filter_by(invocation_id=key)
                            )
                        ).one() == "revoked"
                        return
                    await split.locked(db, fence, group, key, renewed)
                    await db.commit()
                    assert dispatch.launch and dispatch.launch.delegation == previous.delegation
                    assert await original(dispatch.launch, child, description)
                    with pytest.raises(ContractError):
                        await original(dispatch.launch, child, description)
                    attempts = list(
                        await db.scalars(
                            select(SplitAttempt)
                            .filter_by(invocation_id=key)
                            .order_by(SplitAttempt.generation)
                        )
                    )
                    assert [a.state for a in attempts] == ["revoked", "executing"]
                    assert not calls
                    return
                finally:
                    split.dispatch.reset(scope)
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
                await db.scalars(
                    select(SplitAttempt)
                    .filter_by(invocation_id=key)
                    .order_by(SplitAttempt.generation)
                )
            )
            assert [a.state for a in attempts] == ["revoked", "finished"]
            assert attempts[0].checkpoint == attempts[1].checkpoint
            assert attempts[0].lease_digest != attempts[1].lease_digest
            assert calls == ["child"]
    finally:
        if sessions:
            await db.close()
        current_lease.reset(token)
        await replacement.terminalize(seed.run_id)


@pytest.mark.parametrize("mcp", [False, True])
async def test_no_split_without_opt_in_or_with_mcp(db, tmp_path, monkeypatch, mcp):
    registry, seed, prepare = await prepare_team(db, tmp_path, monkeypatch, mcp=mcp)
    monkeypatch.setattr(settings, "team_split_enabled", mcp)
    lease, _ = await adapter.materialize(
        seed, prepare, {name: [AIMessage("unused")] for name in (seed.root_model, seed.child_model)}
    )
    try:
        assert "root/temporary-researcher" not in lease.binding.participant_paths
        assert not any(
            i.endswith((":start_team_task", ":wait_team_task")) for i in lease.descriptor_ids
        )
        assert any(seed.child_name in p for p in lease.binding.participant_paths)
    finally:
        await registry.terminalize(seed.run_id)


async def test_personal_split_keeps_references_only_on_root(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch
):
    from datetime import UTC, datetime

    from app.conversation_reference import tools
    from app.models.conversation import Conversation
    from tests.conftest import TestSession

    registry, seed, prepare = await prepare_team(db, tmp_path, monkeypatch, defaults="personal")
    ctx = seed.graph.context
    monkeypatch.setattr(tools, "async_session", TestSession)

    async def add(title):
        db.add(
            Conversation(
                user_id=ctx.user_id,
                org_id=ctx.org_id,
                tenant_id=ctx.tenant_id,
                agent_id=seed.graph.agent_id,
                agent_name_snapshot="테스트",
                title=title,
                last_activity_at=datetime.now(UTC),
            )
        )
        await db.commit()

    await add("회의 기록 A")
    scripts = {
        seed.root_model: [
            call("search_conversations", "lookup", query="회의 기록"),
            AIMessage("done"),
        ],
        seed.child_model: [AIMessage("unused")],
    }
    lease, _ = await adapter.materialize(seed, prepare, scripts)
    try:
        assert prepare.execution_cfg
        assert any(d.endswith(":start_team_task") for d in lease.descriptor_ids)
        for name in tools.REFERENCE_TOOL_NAMES:
            hits = [d for d in lease.descriptor_ids if d.endswith(":" + name)]
            assert len(hits) == 1 and hits[0].startswith("tool:root:")
        await add("회의 기록 B")
        run = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
        fence = fence_for_run(run).with_config(prepare.execution_cfg)
        await db.commit()
        with run_fence_scope(fence), post_marker_execution(str(run.id)):
            result = await lease.runnable.ainvoke(
                {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
            )
        [reply] = [str(m.content) for m in result["messages"] if isinstance(m, ToolMessage)]
        assert "회의 기록 A" in reply and "회의 기록 B" not in reply
    finally:
        await registry.terminalize(seed.run_id)


@pytest.mark.parametrize(
    ("key", "stopped"),
    [
        ("team_messaging_enabled", False),
        ("inbox_agent_sources_enabled", False),
        ("team_messaging_budget", Decimal(0)),
        ("team_messaging_budget", None),
    ],
)
async def test_default_admission_honors_stop_and_recovers(db, tmp_path, monkeypatch, key, stopped):
    from app.team.settings import read_policy

    for disabled in (True, False):
        registry, seed, prepare = await prepare_team(db, tmp_path, monkeypatch, defaults="company")
        with monkeypatch.context() as env:
            if disabled:
                env.setattr(settings, key, stopped)
            lease, _ = await adapter.materialize(
                seed,
                prepare,
                {name: [AIMessage("unused")] for name in (seed.root_model, seed.child_model)},
            )
            try:
                names = {d.split(":")[-1] for d in lease.descriptor_ids}
                for tool in (
                    "start_team_task",
                    "wait_team_task",
                    "reply_team_message",
                    "send_team_message",
                ):
                    assert (tool in names) == (not disabled), tool
                assert ("root/temporary-researcher" in lease.binding.participant_paths) == (
                    not disabled
                )
                assert any(seed.child_name in p for p in lease.binding.participant_paths)
            finally:
                await registry.terminalize(seed.run_id)
        view = await read_policy(db, seed.graph.context, seed.graph.agent_id)
        assert view.revision == 0 and view.effective.team_parent and view.effective.team_peer
        await db.commit()


@pytest.mark.parametrize("registered", [True, False])
async def test_source_waits_without_model_or_slot(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch, registered
):
    await listening_peer(db, tmp_path, monkeypatch, registered=registered)


async def test_rejected_parallel_question_keeps_the_accepted_wait(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch
):
    await listening_peer(db, tmp_path, monkeypatch, registered=True, rejected_peer=True)


async def test_open_question_reference_survives_an_intermediate_tool(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch
):
    await listening_peer(db, tmp_path, monkeypatch, registered=True, intermediate=True)


async def listening_peer(
    db, tmp_path, monkeypatch, *, registered, rejected_peer=False, intermediate=False
):
    import asyncio

    from sqlalchemy import select

    from app.feature_settings import ASYNC_MAX_CONCURRENT
    from app.models.team import Message, Split

    registry, seed, prepare = await prepare_team(db, tmp_path, monkeypatch)
    org = await db.get_one(Organization, seed.graph.context.org_id)
    org.settings = {
        **org.settings,
        "features": {**org.settings["features"], ASYNC_MAX_CONCURRENT: "1"},
    }
    await db.commit()
    seen = []
    step = peer_model(
        seed, registered, seen, rejected_peer=rejected_peer, intermediate=intermediate
    )

    replies = []

    def observe_reply(self, messages, *args, **kwargs):
        result = step(self, messages, *args, **kwargs)
        message = result.generations[0].message
        assert isinstance(message, AIMessage)
        for tool in message.tool_calls:
            if tool["name"] == "reply_team_message":
                assert not replies and tool["id"] == "answer" and tool["args"]["text"] == "seven"
                replies.append(tool["id"])
                deadline.reschedule(asyncio.get_running_loop().time() + 60)
        return result

    monkeypatch.setattr(kit.GuardedScriptedModel, "_generate", observe_reply)
    scripts = {name: [AIMessage("unused")] for name in (seed.root_model, seed.child_model)}
    lease, _ = await adapter.materialize(seed, prepare, scripts)
    try:
        assert prepare.execution_cfg
        run = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
        fence = fence_for_run(run).with_config(prepare.execution_cfg)
        await db.commit()
        with run_fence_scope(fence), post_marker_execution(str(run.id)):
            async with asyncio.timeout(60) as deadline:
                result = await lease.runnable.ainvoke(
                    {"messages": list(lease.messages)}, lease.config, durability="sync"
                )
        assert replies == ["answer"]
        assert seen[:4] == ["parent", "writer", "writer", "source"]
        assert seen.count("source") == (3 if intermediate else 2) and seen.count("writer") == 3
        assert [
            json.loads(str(m.content))["result"]
            for m in result["messages"]
            if isinstance(m, ToolMessage) and m.name == "wait_team_task"
        ] == ["received", "answered"]
        assert list(await db.scalars(select(Split.state).filter_by(run_id=run.id))) == [
            "returned",
            "returned",
        ]
        assert list(await db.scalars(select(Message.state).filter_by(source_run_id=run.id))) == [
            "consumed",
            "consumed",
        ]
    finally:
        await registry.terminalize(seed.run_id)


async def test_listener_loses_permission_before_first_model(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch
):
    import asyncio

    from sqlalchemy import select

    from app.models.team import Split, SplitAttempt
    from app.services.independent_job_runs import split_count
    from app.team.split import child_scope

    registry, seed, prepare = await prepare_team(db, tmp_path, monkeypatch)
    ctx = seed.graph.context
    observed = []
    original = kit.GuardedScriptedModel._agenerate

    @wraps(original)
    async def observe(self, messages, *args, **kwargs):
        if child_scope.get():
            observed.append("unexpected model")
        if isinstance(messages[-1], ToolMessage) and messages[-1].name == "start_team_task":
            while True:
                item = await db.scalar(
                    select(Split)
                    .filter_by(run_id=seed.run_id)
                    .execution_options(populate_existing=True)
                )
                if (
                    item
                    and item.state == "queued"
                    and await db.scalar(
                        select(SplitAttempt.id).filter_by(invocation_id=item.id, state="executing")
                    )
                ):
                    break
                await db.commit()
                await asyncio.sleep(0.05)
            assert await split_count(db, fence.conversation_id, ctx, working=True) == 0
            assert await split_count(db, fence.conversation_id, ctx, working=False) == 1
            await save_policy(
                db,
                ctx,
                seed.child_agent_id,
                TeamPolicy(revision=1, team_parent=True, team_peer=False),
            )
            await db.commit()
            [*_, started] = plain_tool_results(messages)
            task_id = json.loads(str(started.content))["task_id"]
            return ChatResult(
                generations=[
                    ChatGeneration(message=call("wait_team_task", "wait", task_id=task_id))
                ]
            )
        return await original(self, messages, *args, **kwargs)

    monkeypatch.setattr(kit.GuardedScriptedModel, "_agenerate", observe)
    scripts = {
        seed.root_model: [
            call(
                "start_team_task",
                "source",
                subagent_type=seed.child_name,
                description="answer",
                await_question=True,
            ),
            AIMessage("stopped"),
        ],
        seed.child_model: [AIMessage("unavailable")],
    }
    lease, _ = await adapter.materialize(seed, prepare, scripts)
    try:
        assert prepare.execution_cfg
        run = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
        fence = fence_for_run(run).with_config(prepare.execution_cfg)
        await db.commit()
        with run_fence_scope(fence), post_marker_execution(str(run.id)):
            async with asyncio.timeout(15):
                result = await lease.runnable.ainvoke(
                    {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
                )
        assert not observed
        (wait,) = [
            m
            for m in result["messages"]
            if isinstance(m, ToolMessage) and m.name == "wait_team_task"
        ]
        assert json.loads(str(wait.content)) == {"error": "team_unavailable"}
        assert await split_count(db, run.conversation_id, ctx, working=False) == 0
        assert await db.scalar(select(Split.state).filter_by(run_id=run.id)) == "review"
    finally:
        await registry.terminalize(seed.run_id)


def peer_model(seed, registered, seen, *, rejected_peer=False, intermediate=False):
    import re

    from app.team.split import TEMP, child_scope

    def step(self, messages, *args, **kwargs):
        messages = plain_tool_results(messages)
        item = child_scope.get()
        content = str(messages[-1].content)
        tools = [m for m in messages if isinstance(m, ToolMessage)]

        def emit(m):
            m.usage_metadata = {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}
            return ChatResult(generations=[ChatGeneration(message=m)])

        if item:
            seen.append(item.tool_call_id)
            if item.tool_call_id == "source":
                if not tools:
                    assert "sample count?" in content
                    if intermediate:
                        return emit(call("list_teammates", "check_scope"))
                system = str([m.content for m in messages if m.type == "system"])
                if not tools or tools[-1].name == "list_teammates":
                    (asked,) = [
                        str(m.content) for m in messages if "sample count?" in str(m.content)
                    ]
                    match = re.search(r"question_id[^0-9a-f]+([0-9a-f-]{36})", asked)
                    assert match and match.group(1) not in system
                    return emit(
                        call(
                            "reply_team_message", "answer", question_id=match.group(1), text="seven"
                        )
                    )
                return emit(AIMessage("answered", id="sent"))
            if not tools:
                return emit(call("list_teammates", "people"))
            if tools[-1].name == "list_teammates":
                targets = json.loads(content)
                assert len(targets) == 2
                question = call(
                    "send_team_message",
                    "ask",
                    kind="question",
                    text="sample count?",
                    to=targets[1]["id"],
                    required=True,
                )
                if rejected_peer:
                    from uuid import UUID

                    other = call(
                        "send_team_message",
                        "denied",
                        kind="question",
                        text="out of scope?",
                        to=str(UUID(int=0)),
                        required=False,
                    )
                    question.tool_calls.extend(other.tool_calls)
                return emit(question)
            if rejected_peer:
                (denied,) = [m for m in tools if m.tool_call_id == "denied"]
                assert json.loads(str(denied.content)) == {"error": "team_unavailable"}
            assert "seven" in content
            return emit(AIMessage("received", id="heard"))
        starts = [
            json.loads(str(tool.content))["task_id"]
            for tool in tools
            if tool.name == "start_team_task"
        ]
        if not starts:
            seen.append("parent")
        if len(starts) < 2:
            first = not starts
            return emit(
                call(
                    "start_team_task",
                    "source" if first else "writer",
                    description="answer" if first else "ask",
                    subagent_type=seed.child_name if first == registered else TEMP,
                    **({"await_question": True} if first else {}),
                )
            )
        if len(tools) < 4:
            return emit(
                call("wait_team_task", f"collect-{len(tools)}", task_id=starts[3 - len(tools)])
            )
        assert [json.loads(str(m.content)).get("result") for m in tools[-2:]] == [
            "received",
            "answered",
        ]
        seen.append("finished")
        return emit(AIMessage("finished"))

    return step


@pytest.mark.parametrize(
    "problem", ["duplicate", "missing", "other", "unknown", "wrong", "partial", "stale", "invalid"]
)
def test_wait_proof_requires_one_accepted_question_and_only_known_denials(problem):
    from uuid import uuid4

    from app.services.execution_contract.identity import ContractError
    from app.team.split_checkpoint import verify_question_step

    qid = uuid4()
    name = "send_team_message"
    request = call(name, "ask", kind="question", required=True)
    request.tool_calls.extend(call(name, "another", kind="question").tool_calls)
    accepted = ToolMessage(
        name=name,
        tool_call_id="ask",
        content=json.dumps({"question_id": str(qid), "message_id": str(qid)}),
    )
    rejected = ToolMessage(
        name=name, tool_call_id="another", content=json.dumps({"error": "team_unavailable"})
    )
    verify_question_step([request, accepted, rejected], qid)
    verify_question_step([request, rejected, accepted], qid)
    items = [request, accepted, rejected]
    if problem == "duplicate":
        rejected.tool_call_id = "ask"
    if problem == "missing":
        items.pop()
    if problem == "other":
        rejected.content = json.dumps({"message_id": str(uuid4())})
    if problem == "unknown":
        rejected.content = json.dumps({"error": "unknown"})
    if problem == "wrong":
        request.tool_calls[0]["args"]["required"] = False
    if problem == "partial":
        accepted.content = json.dumps({"question_id": str(qid)})
    if problem == "stale":
        items.extend([call(name, "another", kind="question"), rejected])
    if problem == "invalid":
        rejected.content = "not json"
    with pytest.raises(ContractError):
        verify_question_step(items, qid)
