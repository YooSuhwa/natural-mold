"""A managed recovery may skip only proven child results from this exact turn."""

from dataclasses import replace
from typing import cast
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.base import CheckpointMetadata, CheckpointTuple, empty_checkpoint

from app.agent_runtime.delegated_child_control import ChildTaskLifecycle
from app.agent_runtime.langgraph_streaming import stream_agent_response_langgraph
from app.agent_runtime.recovery_stream import (
    ChildScope,
    RecoveryOutputStarted,
    RecoveryStreamCursor,
    continue_protocol_delivery,
)
from app.agent_runtime.run_recovery_checkpoint import RecoveryCheckpointBlocked
from app.agent_runtime.runtime_config import AgentConfig
from app.chat_recovery.child_results import ChildReturn, plain_return, record_child_return
from app.chat_recovery.fence import RunFence, run_fence_scope
from app.chat_recovery.identity import child_runtime_pin, recovery_runtime_digest
from app.child_tasks import persistence
from app.child_tasks.errors import ChildTaskStopped
from app.models.conversation_child_task import ConversationChildTask
from app.models.conversation_run import ConversationRun
from app.services.conversation_recovery_children import verified_child_scopes
from tests.agent_runtime.langgraph_streaming_fixtures import ProtocolAgent, sse_payload
from tests.agent_runtime.test_chat_recovery_delivery import raw, stored
from tests.agent_runtime.test_chat_recovery_identity import _config


def managed() -> tuple[AgentConfig, ChildTaskLifecycle]:
    cfg = _config()
    lifecycle = ChildTaskLifecycle(cfg.org_context, UUID(cfg.thread_id), uuid4(), "research")
    spec = {"name": "research", "tools": [], "system_prompt": "verify"}
    lifecycle.recovery_pin = child_runtime_pin(
        replace(cfg, agent_id=str(lifecycle.child_agent_id), run_path="subagent"), spec
    )
    cfg.subagents_config = [{**spec, "middleware": [lifecycle.middleware()]}]
    return cfg, lifecycle


def test_only_bound_managed_children_can_enroll() -> None:
    cfg, target = managed()
    original = recovery_runtime_digest(cfg)
    assert original and cfg.subagents_config
    spec = cfg.subagents_config[0]
    assert recovery_runtime_digest(
        replace(cfg, subagents_config=[{**spec, "system_prompt": "new"}])
    ) not in (None, original)
    assert recovery_runtime_digest(replace(cfg, subagents_config=[spec, spec])) is None
    assert recovery_runtime_digest(replace(cfg, thread_id=str(uuid4()))) is None
    assert (
        recovery_runtime_digest(replace(cfg, subagents_config=[{**spec, "middleware": []}])) is None
    )
    target.recovery_pin = None
    assert recovery_runtime_digest(cfg) is None


@pytest.mark.parametrize(
    "fault",
    [
        "none",
        "missing",
        "gap",
        "truncated",
        "changed_call",
        "changed_checkpoint",
        "sibling_receipt",
        "malformed_proof",
        "swapped",
        "cancel_result",
        "actor",
        "old",
        "tenant",
        "call",
        "head",
        "namespace",
        "cancelled",
        "approval",
        "delivery",
    ],
)
async def test_takeover_proves_full_result_and_parallel_pending_child(fault: str) -> None:
    cfg, target = managed()
    run = ConversationRun(
        id=uuid4(), conversation_id=target.conversation_id, tenant_id=cfg.org_context.tenant_id
    )
    rows = [
        ConversationChildTask(
            id=uuid4(),
            run_id=run.id,
            current_run_id=run.id,
            role=target.role,
            child_agent_id=target.child_agent_id,
            tool_call_id=key,
            checkpoint_ns="tools:" + key,
            status="running",
        )
        for key in ("a", "b")
    ]
    row = rows[0]
    row.status = "completed"
    row.result = "x" * 16000
    db = AsyncMock()
    db.scalars.return_value = Mock(all=Mock(return_value=rows))
    db.scalar.return_value = uuid4() if fault == "delivery" else None
    saver = AsyncMock()
    saved = []
    for item in rows:
        cp = empty_checkpoint()
        saved.append(
            CheckpointTuple(
                {
                    "configurable": {
                        "thread_id": cfg.thread_id,
                        "checkpoint_ns": item.checkpoint_ns,
                        "checkpoint_id": cp["id"],
                    }
                },
                cp,
                cast(
                    CheckpointMetadata,
                    {
                        "source": "loop",
                        "moldy_run_id": str(run.id),
                        "moldy_tenant_id": str(run.tenant_id),
                        "lc_subagent_tool_call_id": item.tool_call_id,
                    },
                ),
                None,
                [],
            )
        )
    saver.aget_tuple.side_effect = saved
    row.checkpoint_id = saved[0].checkpoint["id"]
    issue = AIMessage(
        content="",
        tool_calls=[
            {"name": "task", "id": item.tool_call_id, "args": {"subagent_type": target.role}}
            for item in rows
        ],
    )
    result = ToolMessage(
        content="x" * 17008,
        name="task",
        tool_call_id="a",
        artifact={"checkpoint_ns": row.checkpoint_ns},
    )
    if fault == "actor":
        row.child_agent_id = uuid4()
    if fault == "old":
        row.run_id = uuid4()
    if fault == "tenant":
        saved[1].metadata["moldy_tenant_id"] = str(uuid4())
    if fault == "call":
        saved[1].metadata["lc_subagent_tool_call_id"] = "a"
    if fault == "head":
        row.checkpoint_id = "old-head"
    if fault == "namespace":
        result.artifact = {"checkpoint_ns": "tools:b"}
    if fault == "cancelled":
        rows[1].status = "cancelled"
    if fault == "approval":
        saved[1].pending_writes.append(("task", "__interrupt__", True))
    if fault in {
        "missing",
        "gap",
        "truncated",
        "changed_call",
        "changed_checkpoint",
        "sibling_receipt",
        "malformed_proof",
    }:
        full = "x" * 16000 + "private end"
        args = issue.tool_calls[0]["args"]
        if fault == "malformed_proof":
            run.metadata_json = {"recovery_child_results": ["invalid"]}
        if fault != "missing":
            record_child_return(run, row, args, full)
            assert "private end" not in str(run.metadata_json)
        if fault == "changed_call":
            args["description"] = "changed"
        if fault == "sibling_receipt":
            row.id = uuid4()
        if fault == "changed_checkpoint":
            row.checkpoint_id = "other"
            saved[0].checkpoint["id"] = "other"
            saved[0].config["configurable"]["checkpoint_id"] = "other"
        saved[0].checkpoint["channel_values"]["messages"] = [
            AIMessage(content=row.result if fault == "truncated" else full),
            AIMessage(content=""),
        ]
        if fault == "gap":
            scopes = await verified_child_scopes(db, run, cfg, saver, [issue], {})
            cursor = RecoveryStreamCursor.from_events(
                str(run.id), cfg.thread_id, [], children=scopes
            )
            assert cursor.child_returns["tools:a"].text == full
            assert "private end" not in repr(cursor)
            assert set(cursor.child_returns) == {"tools:a"}
        else:
            with pytest.raises(RecoveryCheckpointBlocked):
                await verified_child_scopes(db, run, cfg, saver, [issue], {})
        return
    turn = [issue, result]
    pending = {"a": "b" if fault == "swapped" else "a"}
    if fault == "cancel_result":
        row.status = "cancelled"
        result.status = "error"
        result.artifact = None
        scopes = await verified_child_scopes(db, run, cfg, saver, turn, pending)
        error = stored(0, "tools", {"event": "tool-error", "tool_call_id": "a"})
        cursor = RecoveryStreamCursor.from_events("r", "t", [error], children=scopes)
        assert cursor.visible_tool_call_ids == {"a"}
        assert cursor.tool_phases == {("finish", "a")}
        error["data"]["tool_call_id"] = "b"
        with pytest.raises(RecoveryOutputStarted):
            RecoveryStreamCursor.from_events("r", "t", [error], children=scopes)
    elif fault == "none":
        assert await verified_child_scopes(db, run, cfg, saver, turn, pending) == {
            "tools:a": ChildScope("a", "completed"),
            "tools:b": ChildScope("b", "running"),
        }
    else:
        with pytest.raises(RecoveryCheckpointBlocked):
            await verified_child_scopes(db, run, cfg, saver, turn, pending)


@pytest.mark.parametrize("change", ["none", "revoked", "text", "args", "checkpoint", "cancelled"])
async def test_restored_dispatch_rechecks_locked_child_without_invoking_handler(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    cfg, target = managed()
    run = ConversationRun(id=uuid4(), tenant_id=target.context.tenant_id)
    child = ConversationChildTask(
        id=uuid4(),
        run_id=run.id,
        child_agent_id=target.child_agent_id,
        role=target.role,
        tool_call_id="a",
        checkpoint_ns="tools:a",
        checkpoint_id="head",
        status="completed",
    )
    args = {"description": "research", "subagent_type": target.role}
    record_child_return(run, child, args, "full")
    saved = ChildReturn(child.id, "head", "different" if change == "text" else "full")
    cursor = RecoveryStreamCursor.from_events(
        str(run.id), cfg.thread_id, [], children={"tools:a": ChildScope("a", "completed", saved)}
    )
    session = AsyncMock()
    session.__aenter__.return_value.get.return_value = run
    target.session_scope = Mock(return_value=session)
    locked = AsyncMock(return_value=child)
    monkeypatch.setattr(persistence, "_locked_child", locked)
    if change == "revoked":
        locked.side_effect = ChildTaskStopped("revoked")
    if change == "args":
        args["description"] = "other"
    if change == "checkpoint":
        child.checkpoint_id = "new"
    if change == "cancelled":
        child.status = "cancelled"
    request = Mock(tool_call={"id": "a", "args": args})
    request.runtime.tool_call_id = "a"
    request.runtime.config = {
        "configurable": {
            "thread_id": cfg.thread_id,
            "checkpoint_ns": child.checkpoint_ns,
            "moldy_tenant_id": str(run.tenant_id),
            "moldy_run_id": str(run.id),
        }
    }
    handler = AsyncMock()
    fence = RunFence(run.id, "owner", 2, uuid4(), target.context, target.conversation_id)
    with run_fence_scope(fence), continue_protocol_delivery(cursor):
        if change == "none":
            result = await target.wrap_dispatch(request, handler)
            assert result == plain_return("a", "tools:a", "full")
        else:
            with pytest.raises(ChildTaskStopped):
                await target.wrap_dispatch(request, handler)
    locked.assert_awaited_once_with(
        session.__aenter__.return_value, target.context, child.id, run.id
    )
    handler.assert_not_awaited()


def test_prefix_reuses_only_committed_children_and_scopes_repeated_call_ids() -> None:
    start = stored(
        1,
        "lifecycle",
        {
            "event": "started",
            "namespace": ["tools:a"],
            "cause": {"type": "toolCall", "tool_call_id": "a"},
        },
    )
    output = {**stored(2, "values", {}), "namespace": ["tools:a"], "recovery_output_started": True}
    inner = {
        **stored(3, "tools", {"event": "tool-started", "tool_call_id": "same"}),
        "namespace": ["tools:b"],
    }
    children = {"tools:a": ChildScope("a", "completed"), "tools:b": ChildScope("b", "running")}
    cursor = RecoveryStreamCursor.from_events("r", "t", [start, output, inner], children=children)
    assert cursor.already_started_child(start)
    assert cursor.child_tool_phases == {(("tools:b",), "start", "same")}
    assert not cursor.visible_tool_call_ids and not cursor.last_values
    assert cursor.last_seq == 3 and len(cursor.event_ids) == 3
    for bad in (
        {"namespace": []},
        {"namespace": ["tools:b"]},
        {"namespace": ["tools:x"]},
        {"run_id": "other"},
        {"seq": 1},
        {"id": start["id"]},
    ):
        with pytest.raises(RecoveryOutputStarted):
            RecoveryStreamCursor.from_events(
                "r", "t", [start, {**output, **bad}], children=children
            )
    with pytest.raises(RecoveryOutputStarted):
        RecoveryStreamCursor.from_events(
            "r", "t", [start], children={"tools:a": ChildScope("b", "completed")}
        )


async def test_cancelled_child_cannot_publish_late_success_from_values() -> None:
    failed = {"event": "tool-error", "tool_call_id": "a", "message": ""}
    late = {"event": "tool-finished", "tool_call_id": "a", "status": "complete"}
    sibling = {"event": "tool-finished", "tool_call_id": "b", "status": "complete"}
    prefix = RecoveryStreamCursor.from_events(
        "r", "t", [stored(0, "tools", failed)], children={"tools:a": ChildScope("a", "cancelled")}
    )
    with continue_protocol_delivery(prefix):
        events = [
            sse_payload(chunk)
            async for chunk in stream_agent_response_langgraph(
                ProtocolAgent([raw("tools", late), raw("tools", sibling)]),
                None,
                {"configurable": {"thread_id": "t"}},
                run_id="r",
            )
        ]
    assert [e["params"]["data"] for e in events if e["method"] == "tools"] == [sibling]


def test_async_target_must_match_the_pinned_child_and_delivery_options(monkeypatch):
    from app.agent_runtime.runtime_config import AsyncSubagentTarget
    from app.config import settings

    cfg, child = managed()
    target = AsyncSubagentTarget(str(child.child_agent_id), child.role, "verify")
    cfg.async_subagents = (target,)
    monkeypatch.setattr(settings, "team_messaging_enabled", False)
    assert recovery_runtime_digest(cfg, version=2) is None
    monkeypatch.setattr(settings, "team_messaging_enabled", True)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    assert recovery_runtime_digest(cfg, version=1) is None
    original = recovery_runtime_digest(cfg, version=2)
    assert original
    assert original == recovery_runtime_digest(replace(cfg), version=2)
    for changed in (
        replace(target, notify_parent=False),
        replace(target, update_strategy="interrupt"),
    ):
        cfg.async_subagents = (changed,)
        current = recovery_runtime_digest(cfg, version=2)
        assert current and current != original
    for rejected in (
        (target, target),
        (replace(target, agent_id=str(uuid4())),),
        (replace(target, name="other"),),
    ):
        cfg.async_subagents = rejected
        assert recovery_runtime_digest(cfg, version=2) is None
    cfg.async_subagents = (target,)
    child.recovery_pin = None
    assert recovery_runtime_digest(cfg, version=2) is None
