"""Run local models through actual graph middleware and prepared dispatch."""

from unittest.mock import Mock
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, ToolCall
from sqlalchemy import select

from app.agent_runtime import tool_factory
from app.agent_runtime.prepared_run_dispatch import handle_for, invoke_prepared
from app.agent_runtime.runtime_component_builder import build_agent
from app.chat_recovery.fence import RunOwnershipLost, fence_for_run, run_fence_scope
from app.chat_recovery.receipts import ToolDispatch, confirm_dispatch, reserve_dispatch
from app.config import settings
from app.models.conversation_child_task import ConversationChildTask
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.models.execution_contract import Effect, Participant
from app.models.organization import OrganizationMember
from tests.authz import prepared_adapter_testkit as adapter
from tests.authz import prepared_materialization_testkit as prepared
from tests.authz.runtime_prototype import ScriptedModel
from tests.execution_contract.test_effects import owned
from tests.test_chat_recovery_tool_receipts import builtin


async def test_g04_ordinary_graph(db, monkeypatch):
    _, actor, fence = await owned(db)
    clock = Mock(wraps=tool_factory.build_temporal_context)
    monkeypatch.setattr(tool_factory, "build_temporal_context", clock)

    async def turn():
        call = ToolCall(name="current_datetime", args={}, id="test", type="tool_call")
        model = ScriptedModel(
            responses=[AIMessage(id="one", content="", tool_calls=[call]), AIMessage("done")]
        )
        with run_fence_scope(fence):
            graph = build_agent(model, [builtin("current_datetime")], "Read local time")
            return await graph.ainvoke({"messages": [("user", "Clock")]})

    for _ in range(2):
        assert (await turn())["messages"][-1].content == "done"
    assert clock.call_count == 1
    assert (await db.scalars(select(Effect.state))).all() == ["completed"]
    member = await db.get(OrganizationMember, (actor.org_id, actor.caller_user_id))
    member.status = "removed"
    await db.commit()
    with pytest.raises(RunOwnershipLost):
        await turn()
    assert clock.call_count == 1


@pytest.mark.parametrize("revoked", [False, True])
async def test_g04_prepared_lease_and_g05_child(db, tmp_path, monkeypatch, revoked):
    original = adapter.seed_graph

    async def enroll(*args, **kwargs):
        graph = await original(*args, **kwargs)
        ctx = graph.context
        monkeypatch.setattr(settings, "execution_contract_trials", {ctx.tenant_id: [ctx.org_id]})
        return graph

    monkeypatch.setattr(adapter, "seed_graph", enroll)
    active = await adapter.activate(
        db, tmp_path, monkeypatch, lambda a: {a.root_model: [AIMessage("done")], a.child_model: []}
    )
    seed = active.seeded
    run = await db.get(ConversationRun, seed.run_id, populate_existing=True)
    cfg = active.prepare.execution_cfg
    assert cfg is not None
    token = fence_for_run(run).with_config(cfg)
    assert seed.child_agent_id in dict(token.child_credentials)
    assert token.contract_version == 1
    actors = (await db.scalars(select(Participant).where(Participant.run_id == run.id))).all()
    assert len(actors) == 2
    task = ConversationChildTask(
        id=uuid4(),
        run_id=run.id,
        current_run_id=run.id,
        tool_call_id="delegate",
        child_agent_id=seed.child_agent_id,
        role="assistant",
        checkpoint_ns="child",
        status="running",
    )
    db.add(task)
    await db.commit()
    for child in (None, task.id):
        tool = ToolDispatch("same", "lookup", "a" * 64, True, child_id=child)
        assert await reserve_dispatch(token, tool) is None
        await confirm_dispatch(token, tool, {"ok": True})
    assert set(await db.scalars(select(Effect.path_id))) == {a.path_id for a in actors}
    assert len((await db.scalars(select(ConversationRunToolReceipt))).all()) == 2
    if revoked:
        member = await db.get(OrganizationMember, (token.tenant.org_id, token.tenant.user_id))
        member.status = "removed"
    await db.commit()
    with run_fence_scope(token):
        if revoked:
            with pytest.raises(RunOwnershipLost):
                await invoke_prepared(handle_for(active.lease))
            assert prepared.SENDS == []
        else:
            await invoke_prepared(handle_for(active.lease))
            assert [seed.root_model] == prepared.SENDS
