import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.agent_runtime import delegated_child_control as control
from app.agent_runtime.recovery_tool_middleware import _dispatch
from app.agent_runtime.spend_callback import SpendCallback
from app.chat_recovery.fence import fence_for_run, run_fence_scope
from app.chat_recovery.receipts import (
    ToolDispatch,
    ToolRecoveryBlocked,
    confirm_dispatch,
    reserve_dispatch,
)
from app.config import settings
from app.models.conversation_child_task import ConversationChildTask
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Effect, Participant
from app.services.execution_contract.model_receipts import link_model_receipts
from app.services.spend_events import stage_in_transaction
from app.services.spend_writer import SpendEntry
from tests.authz import prepared_adapter_testkit as adapter


async def test_parallel_invocations_without_instructions_do_not_share_tool_receipts(
    db, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "execution_contract_trials", None)
    active = await adapter.activate(
        db, tmp_path, monkeypatch, lambda a: {a.root_model: [], a.child_model: []}
    )
    seed = active.seeded
    run = await db.get_one(ConversationRun, seed.run_id)
    actor = (
        await db.scalars(
            select(Participant).filter_by(run_id=run.id, actor_agent_id=seed.child_agent_id)
        )
    ).one()
    assert actor.parent_path_id and actor.actor_agent_id
    config = active.prepare.execution_cfg
    assert config
    fence = fence_for_run(run).with_config(config)
    sink = {}
    callback = SpendCallback(config, sink)
    model_ids = {}
    await db.commit()

    @asynccontextmanager
    async def session():
        yield AsyncMock()

    monkeypatch.setattr(control, "child_instructions_allowed", AsyncMock(return_value=False))
    monkeypatch.setattr(control.store, "begin_child_task", AsyncMock(return_value=None))
    lifecycle = control.ChildTaskLifecycle(
        fence.tenant, run.conversation_id, actor.actor_agent_id, "worker", session
    )
    calls = {}
    lock = asyncio.Lock()

    async def invoke(outer):
        cfg = {
            "checkpoint_ns": "parallel",
            "thread_id": str(run.conversation_id),
            "moldy_tenant_id": str(fence.tenant.tenant_id),
            "moldy_run_id": str(run.id),
        }
        request = SimpleNamespace(
            runtime=SimpleNamespace(tool_call_id=outer, config={"configurable": cfg}),
            tool_call={"id": outer, "args": {}},
        )

        async def handler(_):
            nested = SimpleNamespace(
                tool_call={"id": "same", "name": "lookup", "args": {}}, state={}, tool=None
            )
            await asyncio.sleep(0)
            call = replace(_dispatch(cast(control.ToolCallRequest, nested), fence), read_only=True)
            if outer not in model_ids:
                model_ids[outer] = uuid4()
                await callback.on_chat_model_start(
                    {}, [[]], run_id=model_ids[outer], metadata={"lc_agent_name": seed.child_name}
                )
            assert call.delegation_id is not None
            assert call.child_id is None
            async with lock:
                if outer in calls:
                    assert calls[outer] == call
                    assert await reserve_dispatch(fence, call) == {"outer": outer}
                else:
                    assert await reserve_dispatch(fence, call) is None
                    await confirm_dispatch(fence, call, {"outer": outer})
                    calls[outer] = call
            return outer

        return await lifecycle.wrap_dispatch(cast(control.ToolCallRequest, request), handler)

    with run_fence_scope(fence):
        parent = ToolDispatch("same", "lookup", "a" * 64, True)
        assert await reserve_dispatch(fence, parent) is None
        await confirm_dispatch(fence, parent, {"outer": "root"})
        assert await asyncio.gather(invoke("left"), invoke("right")) == ["left", "right"]
        assert await invoke("left") == "left"
        assert calls["left"].storage_id != calls["right"].storage_id
        assert control.current_delegation_id() is None
        with pytest.raises(ToolRecoveryBlocked):
            await reserve_dispatch(fence, calls["left"])
        assert await reserve_dispatch(fence, parent) == {"outer": "root"}
        task = ConversationChildTask(
            id=uuid4(),
            run_id=run.id,
            current_run_id=run.id,
            tool_call_id="left",
            child_agent_id=seed.child_agent_id,
            role="worker",
            checkpoint_ns="parallel",
            status="running",
        )
        db.add(task)
        await db.commit()
        token = control._invocation.set(
            control._Invocation(lifecycle, task.id, run.id, "left", "parallel")
        )
        try:
            tracked = replace(calls["left"], child_id=task.id)
            assert tracked.delegation_id == control.current_delegation_id()
            assert tracked.storage_id == calls["left"].storage_id
            assert await reserve_dispatch(fence, tracked) == {"outer": "left"}
        finally:
            control._invocation.reset(token)
    for model_id in model_ids.values():
        await callback.on_stream_event(
            {"event": "message-finish", "usage": {"input_tokens": 3, "output_tokens": 1}},
            run_id=model_id,
        )
    charges = tuple(sink["_model_charges"].values())
    assert len(charges) == 2
    await stage_in_transaction(
        db,
        [
            SpendEntry(
                event_id=c.event_id,
                date=c.usage_date,
                tenant_id=run.tenant_id,
                org_id=run.org_id,
                user_id=run.user_id,
                agent_id=run.agent_id,
                model_id=c.model_id,
                tokens_in=c.tokens_in,
                tokens_out=c.tokens_out,
                cost_usd=Decimal(str(c.cost_usd or 0)),
            )
            for c in charges
        ],
    )
    await link_model_receipts(db, run, charges)
    rows = (await db.scalars(select(Effect).filter_by(path_id=actor.path_id))).all()
    assert len(rows) == 4 and {row.path_id for row in rows} == {actor.path_id}
    assert {row.item_key for row in rows if row.effect_kind == "model"} == {
        str(call.delegation_id) for call in calls.values()
    }
    assert {row.item_key for row in rows} == {str(call.delegation_id) for call in calls.values()}


async def test_v1_legacy_untracked_child_effect_blocks_second_send(db):
    from tests.execution_contract.test_effects import owned

    run, actor, fence = await owned(db)
    assert actor.actor_agent_id
    lifecycle = control.ChildTaskLifecycle(
        fence.tenant, run.conversation_id, actor.actor_agent_id, "worker"
    )
    with run_fence_scope(fence):
        call = ToolDispatch("legacy", "send", "a" * 64, False, slot="issuer:legacy")
        assert await reserve_dispatch(fence, call) is None
        token = control._invocation.set(control._Untracked(lifecycle, run.id, "left", "parallel"))
        try:
            with pytest.raises(ToolRecoveryBlocked):
                await reserve_dispatch(
                    fence, replace(call, delegation_id=control.current_delegation_id())
                )
        finally:
            control._invocation.reset(token)
    assert len((await db.scalars(select(Effect))).all()) == 1


async def test_nested_task_cannot_restart_at_root_with_instructions_disabled():
    from langchain_core.messages import ToolMessage

    from app.authz.org_context import OrgContext

    ctx = OrgContext(user_id=uuid4(), tenant_id=uuid4(), org_id=uuid4())
    lifecycle = control.ChildTaskLifecycle(ctx, uuid4(), uuid4(), "worker")
    handler = AsyncMock()
    token = control._invocation.set(control._Untracked(lifecycle, uuid4(), "parent", "ns"))
    try:
        result = await lifecycle.wrap_dispatch(
            cast(
                control.ToolCallRequest,
                SimpleNamespace(
                    runtime=SimpleNamespace(tool_call_id="nested"), tool_call={"id": "nested"}
                ),
            ),
            handler,
        )
        assert isinstance(result, ToolMessage) and result.status == "error"
        handler.assert_not_awaited()
    finally:
        control._invocation.reset(token)


async def test_direct_task_is_bound_to_participant_and_original_deadline(db, monkeypatch, tmp_path):
    from datetime import UTC, datetime, timedelta

    from app.child_tasks.errors import ChildTaskStopped
    from app.child_tasks.persistence import _require_direct_child
    from app.models.execution_contract import ExecutionRequest

    monkeypatch.setattr(settings, "execution_contract_trials", None)
    active = await adapter.activate(
        db, tmp_path, monkeypatch, lambda a: {a.root_model: [], a.child_model: []}
    )
    run = await db.get_one(ConversationRun, active.seeded.run_id)
    fence = fence_for_run(run)
    child = active.seeded.child_agent_id
    await _require_direct_child(db, fence.tenant, run.id, child)
    with pytest.raises(ChildTaskStopped):
        await _require_direct_child(db, fence.tenant, run.id, run.agent_id)
    req = (await db.scalars(select(ExecutionRequest).filter_by(root_run_id=run.id))).one()
    req.deadline = datetime.now(UTC) - timedelta(seconds=1)
    await db.flush()
    with pytest.raises(ChildTaskStopped):
        await _require_direct_child(db, fence.tenant, run.id, child)
