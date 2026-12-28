"""Graph interruption, historical cards and fresh review at the send boundary."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.recovery_tool_middleware import RecoveryToolMiddleware
from app.agent_runtime.runtime.connection_guard_order import (
    ProtectedApprovalMiddleware,
    bind_approval_tools,
    with_saved_names,
)
from app.approvals import recording, service
from app.approvals.asked_calls import asked_cards_scope
from app.chat_recovery.fence import RunFence, claim_run_owner, run_fence_scope
from app.models import ApprovalGrant, ConversationRun, ConversationRunToolReceipt
from app.models.resource_policy import ToolCallWindow
from app.tool_gateway.contracts import Allow, ToolCallContext
from app.tool_gateway.gateway import Gateway
from app.tool_gateway.langchain import GatewayTool
from app.tool_gateway.names import with_key
from app.tools.keys import ToolRef, attach_tool_ref
from app.tools.tiers import builtin_tier
from tests.authz.g03_support import seed_conversation
from tests.test_approval_requests import _interrupted_run, _record
from tests.test_asked_calls import APPROVE, RULE, Model, answers, ask, cards, says
from tests.test_asked_calls import saver as saver
from tests.tool_gateway.test_grant_dispatch import Delivery, _setup, limit_one_call
from tests.tool_gateway.test_names import registered


def _where(run: ConversationRun) -> RunnableConfig:
    return {
        "configurable": {
            "thread_id": "t",
            "moldy_run_id": str(run.id),
            "moldy_tenant_id": str(run.tenant_id),
        }
    }


async def _resume(
    db: AsyncSession, run: ConversationRun, interrupt: Any, *, legacy: bool = False
) -> tuple[ConversationRun, Command]:
    run.status, run.is_active = "interrupted", False
    await db.commit()
    [request] = await _record(db, run, service.PendingInterrupt(interrupt.id, interrupt.value))
    if legacy:
        await db.execute(
            delete(ApprovalGrant).where(ApprovalGrant.approval_request_id == request.id)
        )
    resumed = ConversationRun(
        conversation_id=run.conversation_id,
        agent_id=run.agent_id,
        user_id=run.user_id,
        org_id=run.org_id,
        tenant_id=run.tenant_id,
        source="resume",
        run_source=run.run_source,
        parent_run_id=run.id,
        status="running",
        owner_generation=1,
        is_active=True,
    )
    db.add(resumed)
    await db.flush()
    responses = {interrupt.id: {"decisions": [APPROVE]}}
    await recording.claim_resume(
        db,
        parent_run_id=run.id,
        responses=responses,
        actor_id=run.user_id,
        resumed_run_id=resumed.id,
    )
    await db.commit()
    return resumed, Command(resume=responses)


async def owner(db: AsyncSession, row: ConversationRun, recovered: bool) -> RunFence | None:
    if not recovered:
        return None
    row.owner_generation = 0
    fence = claim_run_owner(row, "worker")
    await db.commit()
    return fence


@pytest.mark.parametrize("recovered", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("native", [False, True])
async def test_an_approved_graph_dispatch_consumes_the_card_that_stopped_it(
    db: AsyncSession,
    saver: InMemorySaver,
    legacy: bool,
    native: bool,
    recovered: bool,
) -> None:
    original = await _interrupted_run(db, await seed_conversation(db))
    original.run_source = "CHAT"
    original.status, original.is_active = "running", True
    await db.commit()
    transport = Delivery()

    @tool
    async def send_note(count: int) -> str:
        """Send one note."""
        transport.sent.append("c1")
        return "delivered"

    def agent(message: AIMessage, *, previous: bool = False) -> Any:
        ctx = ToolCallContext(
            tenant_id=str(original.tenant_id),
            org_id=str(original.org_id),
            user_id=str(original.user_id),
        )
        adapter = GatewayTool(transport.descriptor, Gateway(transport, timeout_seconds=30), ctx)
        tools = [send_note] if native else [adapter]
        step = HumanInTheLoopMiddleware if previous else ProtectedApprovalMiddleware
        approvals = step(interrupt_on={"send_note": RULE})
        bind_approval_tools([approvals], tools)
        return create_agent(
            Model(messages=iter([message])),
            tools,
            checkpointer=saver,
            middleware=[approvals, RecoveryToolMiddleware()] if recovered else [approvals],
        )

    first = says(ask("send_note", {"count": 1}, "c1"))
    with run_fence_scope(await owner(db, original, recovered)):
        out = await agent(first, previous=legacy).ainvoke(
            {"messages": [("user", "send")]}, _where(original), durability="sync"
        )
    [asked] = out["__interrupt__"]
    assert not transport.sent
    assert ("approval_target" in asked.value["review_configs"][0]) is not legacy
    resumed, command = await _resume(db, original, asked, legacy=legacy)
    with asked_cards_scope(await cards()), run_fence_scope(await owner(db, resumed, recovered)):
        result = await agent(AIMessage("done")).ainvoke(command, _where(resumed), durability="sync")
    assert answers(result, "c1") == ["delivered"]
    assert transport.sent == ["c1"]
    grant = await db.scalar(select(ApprovalGrant).execution_options(populate_existing=True))
    assert grant and grant.status == "consumed" and grant.consumed_run_id == resumed.id
    assert grant.tool_call_id == "c1" and grant.args_digest == service.digest({"count": 1})
    if recovered:
        receipt = await db.get_one(ConversationRunToolReceipt, (resumed.id, "c1"))
        assert receipt.approval_grant_id == grant.id and receipt.resource_key == grant.resource_key
        assert receipt.status == "completed" and receipt.outcome == "success"


@pytest.mark.parametrize("recovered", [False, True])
@pytest.mark.parametrize("limited", [False, True])
async def test_rebuilt_graph_requests_fresh_consent_before_sending_to_a_changed_target(
    db: AsyncSession,
    saver: InMemorySaver,
    recovered: bool,
    limited: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = await _interrupted_run(db, await seed_conversation(db))
    run.run_source = "CHAT"
    if limited:
        limit_one_call(db, run, monkeypatch)
    await db.commit()
    transport = Delivery()

    def agent(message: AIMessage) -> Any:
        ctx = ToolCallContext(
            tenant_id=str(run.tenant_id), org_id=str(run.org_id), user_id=str(run.user_id)
        )
        adapter = GatewayTool(transport.descriptor, Gateway(transport, timeout_seconds=30), ctx)
        approvals = ProtectedApprovalMiddleware(interrupt_on={"send_note": RULE})
        bind_approval_tools([approvals], [adapter])
        return create_agent(
            Model(messages=iter([message])),
            [adapter],
            checkpointer=saver,
            middleware=[RecoveryToolMiddleware(), approvals] if recovered else [approvals],
        )

    first = says(ask("send_note", {"count": 1}, "c1"))
    run.status, run.is_active = "running", True
    await db.commit()
    with run_fence_scope(await owner(db, run, recovered)):
        out = await agent(first).ainvoke(
            {"messages": [("user", "send")]}, _where(run), durability="sync"
        )
    [asked] = out["__interrupt__"]
    resumed, command = await _resume(db, run, asked)
    transport.descriptor = replace(transport.descriptor, destination_fingerprint="d" * 64)
    with asked_cards_scope(await cards()), run_fence_scope(await owner(db, resumed, recovered)):
        result = await agent(AIMessage("done")).ainvoke(command, _where(resumed), durability="sync")
    assert not transport.sent
    [fresh] = result["__interrupt__"]
    assert fresh.value["action_requests"][0]["approval_reason"] == "destination_changed"
    assert await db.get(ConversationRunToolReceipt, (resumed.id, "c1")) is None
    before_approval = await db.scalar(select(ToolCallWindow.calls))
    approved, command = await _resume(db, resumed, fresh)
    with run_fence_scope(await owner(db, approved, recovered)):
        final = await agent(AIMessage("done")).ainvoke(command, _where(approved), durability="sync")
    assert answers(final, "c1") == ["delivered"]
    assert before_approval is None
    assert await db.scalar(select(ToolCallWindow.calls)) == (1 if limited else None)
    receipt = await db.get_one(ConversationRunToolReceipt, (approved.id, "c1"))
    assert (
        receipt.approval_grant_id and receipt.status == "completed" and receipt.outcome == "success"
    )
    assert transport.sent == ["c1"]
    grants = await db.scalars(select(ApprovalGrant.status))
    assert sorted(grants) == ["consumed", "invalidated"]


@pytest.mark.parametrize("occupied", [False, True])
async def test_withdrawn_preapproval_does_not_spend_the_last_call_while_waiting(
    db: AsyncSession, saver: InMemorySaver, monkeypatch: pytest.MonkeyPatch, occupied: bool
) -> None:
    ctx, call, run = await _setup(db, ask=False)
    policy, _ = limit_one_call(db, run, monkeypatch)
    policy.preapprove_tier3 = True
    policy.preapproved_fingerprint = builtin_tier(call.descriptor.call_name).tool_fingerprint
    await db.commit()
    transport = Delivery()
    gateway = Gateway(transport, timeout_seconds=30)
    ready = await gateway.prepare(ctx, call.call_id, call.descriptor.call_name, call.arguments)
    assert isinstance(ready, Allow)
    policy.preapprove_tier3 = False
    policy.preapproved_fingerprint = None
    await db.commit()
    first = says(ask(call.descriptor.call_name, dict(call.arguments), call.call_id))
    agent = create_agent(
        Model(messages=iter([first, AIMessage("done")])),
        [GatewayTool(call.descriptor, gateway, ctx)],
        checkpointer=saver,
        middleware=[RecoveryToolMiddleware()],
    )
    with run_fence_scope(await owner(db, run, True)):
        pending = await agent.ainvoke(
            {"messages": [HumanMessage("send")]}, _where(run), durability="sync"
        )
    [card] = pending["__interrupt__"]
    assert card.value["action_requests"][0]["approval_reason"] == "approval_required"
    assert not transport.sent
    assert await db.get(ConversationRunToolReceipt, (run.id, call.call_id)) is None
    assert await db.scalar(select(ToolCallWindow.calls)) is None

    if occupied:
        manual = replace(ctx, run_id=None, explicit_invocation=True)
        assert (await gateway.execute(manual, replace(call, call_id="other"))).outcome == "success"
    resumed, command = await _resume(db, run, card)
    with run_fence_scope(await owner(db, resumed, True)):
        final = await agent.ainvoke(command, _where(resumed), durability="sync")
    grant = (
        await db.scalars(select(ApprovalGrant).execution_options(populate_existing=True))
    ).one()
    receipt = await db.get_one(ConversationRunToolReceipt, (resumed.id, call.call_id))
    assert receipt.status == "completed"
    assert await db.scalar(select(ToolCallWindow.calls)) == 1
    if occupied:
        [notice] = answers(final, call.call_id)
        assert "분당 호출 한도" in notice and transport.sent == ["other"]
        assert grant.status == "approved" and grant.consumed_at is None
        assert receipt.outcome == "refused" and receipt.approval_grant_id is None
    else:
        assert answers(final, call.call_id) == ["delivered"] and transport.sent == [call.call_id]
        assert grant.status == "consumed" and grant.consumed_run_id == resumed.id
        assert receipt.outcome == "success" and receipt.approval_grant_id == grant.id


async def test_reviewed_room_clock_uses_its_native_payload_and_consumes_the_grant_once(
    db: AsyncSession, saver: InMemorySaver
) -> None:
    from app.agent_runtime.room_clock_approval import RoomClockTool
    from app.agent_runtime.tool_factory import _build_current_datetime_tool
    from app.conversation_gate.policy import GatePolicy
    from app.conversation_gate.room_approval_checkpoint import checked_room_approval_payload

    conversation = await seed_conversation(db)
    run = await _interrupted_run(db, conversation)
    run.run_source = "CHAT"
    run.status, run.is_active = "running", True
    await db.commit()

    def agent(message: AIMessage) -> Any:
        clock = _build_current_datetime_tool(RoomClockTool)
        approval = ProtectedApprovalMiddleware(
            interrupt_on={clock.name: {"allowed_decisions": ["approve", "reject"]}}
        )
        bind_approval_tools([approval], [clock], strict_room=True)
        return create_agent(
            Model(messages=iter([message])),
            [clock],
            checkpointer=saver,
            middleware=[approval, RecoveryToolMiddleware()],
        )

    with run_fence_scope(await owner(db, run, True)):
        first = await agent(says(ask("current_datetime", {}, "clock-1"))).ainvoke(
            {"messages": [("user", "time")]}, _where(run), durability="sync"
        )
    [slot] = first["__interrupt__"]
    policy = GatePolicy(
        conversation.tenant_id, "observe", surface="room_text", output_hold="complete"
    )
    assert checked_room_approval_payload(policy, slot.value) == slot.value
    resumed, command = await _resume(db, run, slot)
    with run_fence_scope(await owner(db, resumed, True)):
        result = await agent(AIMessage("done")).ainvoke(command, _where(resumed), durability="sync")
    [clock_result] = answers(result, "clock-1")
    assert "now_iso" in clock_result
    receipt = await db.get_one(ConversationRunToolReceipt, (resumed.id, "clock-1"))
    grant = await db.scalar(select(ApprovalGrant).execution_options(populate_existing=True))
    assert grant and grant.status == "consumed" and grant.tool_call_id == "clock-1"
    assert receipt.approval_grant_id == grant.id


@pytest.mark.parametrize("recovered", [False, True])
@pytest.mark.parametrize("change", ["legacy", "same", "owner", "definition", "destination"])
async def test_a_shared_old_name_cannot_bind_an_unidentified_grant_to_a_new_tool(
    db: AsyncSession, saver: InMemorySaver, change: str, recovered: bool
) -> None:
    run = await _interrupted_run(db, await seed_conversation(db))
    run.run_source = "CHAT"
    run.status, run.is_active = "running", True
    old = "http_request"
    first, second = registered("날씨 조회"), registered("환율 조회")
    current, replacement = registered(old), registered(old)
    db.add_all([first, second, current, replacement])
    await db.commit()
    transport = Delivery()
    transport.kind = "http"
    transport.descriptor = replace(
        transport.descriptor,
        executor="http",
        call_name=old,
        resource_key=f"tool:{first.id if change == 'legacy' else current.id}",
        source_name=old,
    )

    def agent(message: AIMessage, *, initial: bool = False) -> Any:
        ctx = ToolCallContext(
            tenant_id=str(run.tenant_id), org_id=str(run.org_id), user_id=str(run.user_id)
        )
        gateway = Gateway(transport, timeout_seconds=30)
        tools = [GatewayTool(transport.descriptor, gateway, ctx)]
        if not initial:
            for source in (first, second):
                key = f"tool:{source.id}"
                name = with_key(source.name, "http", key)
                sibling = GatewayTool(
                    replace(transport.descriptor, call_name=name, resource_key=key), gateway, ctx
                )
                attach_tool_ref(sibling, ToolRef(key, name, previous=old))
                tools.append(sibling)
        step = (
            HumanInTheLoopMiddleware
            if initial and change == "legacy"
            else ProtectedApprovalMiddleware
        )
        middleware = with_saved_names([step(interrupt_on={old: RULE})], tools)
        bind_approval_tools(middleware, tools)
        if recovered:
            middleware.insert(0, RecoveryToolMiddleware())
        return create_agent(
            Model(messages=iter([message])), tools, checkpointer=saver, middleware=middleware
        )

    with run_fence_scope(await owner(db, run, recovered)):
        output = await agent(says(ask(old, {"count": 1}, "c1")), initial=True).ainvoke(
            {"messages": [("user", "조회")]}, _where(run), durability="sync"
        )
    [asked] = output["__interrupt__"]
    assert ("approval_target" in asked.value["review_configs"][0]) is (change != "legacy")
    resumed, command = await _resume(db, run, asked, legacy=change == "legacy")
    if change in {"owner", "legacy"}:
        linked = replacement if change == "owner" else current
        transport.descriptor = replace(transport.descriptor, resource_key=f"tool:{linked.id}")
    if change == "definition":
        transport.descriptor = replace(transport.descriptor, definition_fingerprint="d" * 64)
    if change == "destination":
        transport.descriptor = replace(transport.descriptor, destination_fingerprint="d" * 64)
    with asked_cards_scope(await cards()), run_fence_scope(await owner(db, resumed, recovered)):
        result = await agent(AIMessage("done")).ainvoke(command, _where(resumed), durability="sync")
    grant = await db.scalar(select(ApprovalGrant).execution_options(populate_existing=True))
    assert grant is not None
    if change == "same":
        assert answers(result, "c1") == ["delivered"]
        assert transport.sent == ["c1"]
        assert grant.status == "consumed" and grant.resource_key == f"tool:{current.id}"
        return
    assert not transport.sent
    assert await db.get(ConversationRunToolReceipt, (resumed.id, "c1")) is None
    if change in {"definition", "destination"}:
        [fresh] = result["__interrupt__"]
        assert fresh.value["action_requests"][0]["approval_reason"] == f"{change}_changed"
        assert grant.status == "invalidated" and grant.invalid_reason == f"{change}_changed"
        approved, command = await _resume(db, resumed, fresh)
        with run_fence_scope(await owner(db, approved, recovered)):
            final = await agent(AIMessage("done")).ainvoke(
                command, _where(approved), durability="sync"
            )
        assert answers(final, "c1") == ["delivered"]
        assert transport.sent == ["c1"]
        receipt = await db.get_one(ConversationRunToolReceipt, (approved.id, "c1"))
        assert receipt.approval_grant_id and receipt.approval_grant_id != grant.id
        return
    [denied] = answers(result, "c1")
    assert "tool_name_ambiguous" in denied
    if change == "legacy":
        assert grant.tool_call_id.startswith("legacy:"), (grant.tool_call_id, grant.resource_key)
        assert grant.resource_key == f"builtin:{old}"
    else:
        assert grant.resource_key == f"tool:{current.id}"
    assert grant.consumed_run_id is None
