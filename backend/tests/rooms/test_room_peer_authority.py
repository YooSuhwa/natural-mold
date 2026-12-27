from __future__ import annotations

from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select

from app.agent_runtime.room_peer_tool import peer_targets
from app.approvals.tool_modes import AuditTarget, ToolApprovalPlan
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import recheck_room_execution, room_context_for_run
from app.authz.runtime import get_authz
from app.chat_recovery.fence import RunFence, claim_run_owner, run_fence_scope
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.dependencies import get_org_context
from app.exceptions import AppError
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment
from app.services import conversation_run_queue_worker, room_peer_recovery
from app.services.conversation_run_state import transition_run
from app.services.room_peer_child import start_parked_peer_child
from app.services.room_peer_delegations import admit_peer_question
from app.services.room_result_recovery import recover_room_result
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, make_direct_work
from tests.rooms.room_model_supplement_fixture import start_supplement_room
from tests.rooms.test_room_retry_versions import _start_first_run
from tests.rooms.test_room_supplement_result_source import _finish, _Physical
from tests.test_ag_ui_pending_checkpoint import PausedChat, ask


@pytest.fixture
async def peers(
    room_share_sessions: None, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> DirectWork:
    async with TestSession() as db:
        work = await make_direct_work(db, agent_count=4)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr(conversation_run_queue_worker, "async_session", TestSession)
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: work.authz)
    monkeypatch.setitem(test_app.dependency_overrides, get_org_context, lambda: work.actor)
    monkeypatch.setattr(room_peer_recovery, "current_authz", lambda: work.authz)
    await bind_request_authz(work.authz)
    return work


def _plan(room: RoomExecutionContext) -> ToolApprovalPlan:
    return ToolApprovalPlan(
        "chat",
        audit=AuditTarget(
            room.tenant_id, room.org_id, room.user_id, str(room.agent_id), str(room.conversation_id)
        ),
    )


async def _admit(
    peers: DirectWork,
    room: RoomExecutionContext,
    policy: GatePolicy,
    fence: RunFence,
    target_id: UUID,
) -> RoomPeerDelegation:
    with run_fence_scope(fence):
        async with TestSession() as db:
            receipt = await admit_peer_question(
                db,
                room,
                policy,
                _plan(room),
                target_id=target_id,
                call_id="peer_question",
                question="이달의 실적을 확인해 주세요.",
                authz=peers.authz,
            )
            await db.commit()
            return receipt


async def _dispatch(
    peers: DirectWork,
    room: RoomExecutionContext,
    receipt: RoomPeerDelegation,
    saver: InMemorySaver,
) -> tuple[RoomExecutionContext, RunFence]:
    async with TestSession() as db:
        run = await db.get_one(ConversationRun, receipt.parent_run_id)
        conversation = await db.get_one(Conversation, room.conversation_id)
        paused = PausedChat(db, run, conversation, room, saver)
        graph = paused.graph(tools=ask({"type": "room_peer_wait", "receipt_id": str(receipt.id)}))
        state = await graph.ainvoke({"answers": []}, paused.config(), durability="sync")
        [slot] = state["__interrupt__"]
        await transition_run(db, run, "interrupted", interrupt_id=slot.id)
        await db.commit()
    async with TestSession() as db:
        child = await start_parked_peer_child(db, peers.actor, receipt.id, authz=peers.authz)
        await db.commit()
    run_id, _ = await _start_first_run(peers, child.id)
    async with TestSession() as db:
        context = await room_context_for_run(db, run_id, actor=peers.actor, authz=peers.authz)
        assert context.agent_id == receipt.target_agent_id
        assert context.request_id == room.request_id
        await recheck_room_execution(db, context, authz=peers.authz, before_model=True)
        run = await db.get_one(ConversationRun, run_id)
        fence = claim_run_owner(run, "peer-worker")
        await db.commit()
    return context, fence


async def test_second_peer_can_run_but_cannot_delegate_to_a_third_peer(
    peers: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    room, policy, fence = await start_supplement_room(peers, client, monkeypatch, "off")
    _, first, second, third = peers.agents
    for depth, target in enumerate((first, second), start=1):
        async with TestSession() as db:
            offered = dict(await peer_targets(db, room, policy, _plan(room), peers.authz))
            assert str(target.id) in offered and str(third.id) in offered
        receipt = await _admit(peers, room, policy, fence, target.id)
        assert (receipt.status, receipt.depth) == ("accepted", depth)
        room, fence = await _dispatch(peers, room, receipt, saver)
    async with TestSession() as db:
        assert not await peer_targets(db, room, policy, _plan(room), peers.authz)
    with pytest.raises(GateRejected) as blocked:
        await _admit(peers, room, policy, fence, third.id)
    assert blocked.value.reason == GateReason.POLICY_BLOCKED
    async with TestSession() as db:
        assert (
            await db.scalar(
                select(RoomPeerDelegation.id).where(RoomPeerDelegation.parent_run_id == room.run_id)
            )
            is None
        )
        await recheck_room_execution(db, room, authz=peers.authz, before_model=True)


async def test_completed_parent_invalidates_unclaimed_peer_work_before_recovery(
    peers: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    room, policy, fence = await start_supplement_room(peers, client, monkeypatch, "off")
    receipt = await _admit(peers, room, policy, fence, peers.agents[1].id)
    assert receipt.status == "accepted"
    result, _ = await _finish(_Physical(peers, client, room, fence.run_id, policy, fence), ["done"])
    assert result is not None
    assert await recover_room_result(peers.actor, fence.run_id)
    async with TestSession() as db:
        parent = await db.get_one(RoomAssignment, room.assignment_id)
        assert parent.status == "completed"
        with pytest.raises(AppError) as denied:
            await recheck_room_execution(db, room, authz=peers.authz, before_model=True)
        assert denied.value.status == 404
    for recovered in (False, True):
        if recovered:
            await room_peer_recovery.recover_parked_peer_children()
        async with TestSession() as db:
            stored = await db.get_one(RoomPeerDelegation, receipt.id)
            assert stored.child_assignment_id is None
            if recovered:
                assert stored.status == "closed"
            with pytest.raises(AppError) as expired:
                await start_parked_peer_child(db, peers.actor, receipt.id, authz=peers.authz)
            assert expired.value.status == 404


async def test_completed_assignment_revokes_running_peer_before_cleanup(
    peers: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    room, policy, fence = await start_supplement_room(peers, client, monkeypatch, "off")
    receipt = await _admit(peers, room, policy, fence, peers.agents[1].id)
    child, owner = await _dispatch(peers, room, receipt, saver)
    async with TestSession() as db:
        await recheck_room_execution(db, child, authz=peers.authz, before_tool=True)
        parent = await db.get_one(RoomAssignment, room.assignment_id)
        parent.status, parent.wait_reason = "completed", None
        await db.commit()
    for before_model in (True, False):
        async with TestSession() as db:
            with pytest.raises(AppError) as expired:
                await recheck_room_execution(
                    db,
                    child,
                    authz=peers.authz,
                    before_model=before_model,
                    before_tool=not before_model,
                )
            assert expired.value.status == 404
    await room_peer_recovery.recover_parked_peer_children()
    async with TestSession() as db:
        assert (await db.get_one(RoomPeerDelegation, receipt.id)).status == "closed"
        assert (await db.get_one(ConversationRun, owner.run_id)).cancel_requested_at is not None
