"""Resolve the protected question a parked Room parent admitted for its named child."""

from __future__ import annotations

from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.tool_modes import DELEGATION, ToolApprovalPlan
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.room_access import room_not_found
from app.authz.room_execution_actor import (
    RoomWorkActor,
    load_room_work_actor,
    require_room_writable,
)
from app.authz.room_peer_sender import peer_sender
from app.authz.service import AuthzService
from app.chat_recovery.identity import recovery_digest
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_message_source import ExecutionText
from app.conversation_gate.room_question_fields import room_question_runtime_enabled
from app.conversation_gate.room_text import read_room_text_policy
from app.conversation_gate.stream_text import checked_message_text
from app.guardrails.policy import tool_risk_from_settings
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment, RoomRequest, RoomTask
from app.models.room_work_execution import RoomAssignmentRun
from app.security.ag_ui_delivery_envelope import DeliveryIdentity, open_delivery
from app.services.room_peer_delegations import peer_decision
from app.services.room_work import (
    _new_attempt,
    assignment_policy_current,
    room_agent_runtime_policy,
)
from app.services.room_work_budget import check_assignment_budget
from app.tools.keys import agent_ref


async def _question(
    db: AsyncSession,
    actor: OrgContext,
    peer: RoomPeerDelegation,
    authz: AuthzService,
) -> tuple[RoomWorkActor, RoomRequest, GatePolicy, str]:
    parent = await db.get_one(RoomAssignment, peer.parent_assignment_id, populate_existing=True)
    request = await db.get_one(RoomRequest, peer.request_id, populate_existing=True)
    if (
        (actor.tenant_id, actor.org_id, actor.user_id)
        != (request.tenant_id, request.org_id, request.requester_user_id)
        or parent.status != "waiting"
        or parent.wait_reason != "peer_reply"
        or not parent.is_current
        or parent.hold_reason is not None
        or parent.agent_id == peer.target_agent_id
    ):
        raise room_not_found()
    latest = (
        select(RoomAssignmentRun.run_id)
        .where(
            RoomAssignmentRun.assignment_id == parent.id,
            RoomAssignmentRun.binding_id == parent.binding_id,
        )
        .order_by(RoomAssignmentRun.request_run_number.desc())
        .limit(1)
        .scalar_subquery()
    )
    conversation_id = await db.scalar(
        select(ConversationRun.conversation_id).where(
            ConversationRun.id == peer.parent_run_id,
            ConversationRun.id == latest,
            ConversationRun.agent_id == parent.agent_id,
            ConversationRun.status == "interrupted",
            ConversationRun.interrupt_id.is_not(None),
            ConversationRun.metadata_json["room_peer_wait"]["receipt"].as_string() == str(peer.id),
            ConversationRun.metadata_json["room_peer_wait"]["interrupt"].as_string()
            == ConversationRun.interrupt_id,
            ConversationRun.cancel_requested_at.is_(None),
            ConversationRun.org_id == actor.org_id,
            ConversationRun.tenant_id == actor.tenant_id,
            ConversationRun.user_id == actor.user_id,
        )
    )
    if conversation_id is None:
        raise room_not_found()
    target, policy, question = await checked_peer_source(
        db, actor, peer, parent, request, conversation_id, authz
    )
    return target, request, policy, question


async def checked_peer_source(
    db: AsyncSession,
    actor: OrgContext,
    peer: RoomPeerDelegation,
    parent: RoomAssignment,
    request: RoomRequest,
    conversation_id: UUID,
    authz: AuthzService,
) -> tuple[RoomWorkActor, GatePolicy, str]:
    target, policy, question, decision = await current_peer_question(
        db, actor, peer, parent, request, conversation_id, authz
    )
    if decision != "auto":
        from app.approvals.room_native_peer import requester_approved_peer

        if decision != "ask" or not await requester_approved_peer(db, peer, actor.user_id):
            raise GateRejected(GateReason.POLICY_BLOCKED)
    return target, policy, question


async def current_peer_question(
    db: AsyncSession,
    actor: OrgContext,
    peer: RoomPeerDelegation,
    parent: RoomAssignment,
    request: RoomRequest,
    conversation_id: UUID,
    authz: AuthzService,
) -> tuple[RoomWorkActor, GatePolicy, str, str]:
    if (
        (
            request.tenant_id,
            request.org_id,
            request.requester_user_id,
            request.id,
            parent.id,
            parent.task_id,
        )
        != (
            actor.tenant_id,
            actor.org_id,
            actor.user_id,
            peer.request_id,
            peer.parent_assignment_id,
            peer.parent_task_id,
        )
        or not parent.is_current
        or parent.room_id != peer.room_id
        or parent.request_id != request.id
    ):
        raise room_not_found()
    sender = await load_room_work_actor(db, actor, peer.room_id, parent.agent_id, authz)
    target = await load_room_work_actor(db, actor, peer.room_id, peer.target_agent_id, authz)
    require_room_writable(sender)
    require_room_writable(target)
    if (
        sender.roster.id != parent.room_agent_id
        or target.roster.id != peer.target_roster_id
        or sender.period.id != request.member_period_id
        or target.period.id != request.member_period_id
        or not await assignment_policy_current(
            db, parent, sender.agent, requester_user_id=actor.user_id
        )
    ):
        raise room_not_found()
    policy = await read_room_text_policy(db, actor.tenant_id)
    if (
        not room_question_runtime_enabled(policy)
        or room_policy_semantic_digest(policy) != peer.policy_digest
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    identity = DeliveryIdentity(
        actor.tenant_id,
        actor.org_id,
        actor.user_id,
        conversation_id,
        str(peer.id),
        peer.parent_run_id,
        "room",
        parent.id,
        str(target.agent.id),
        "room_peer_delegations.question.v1",
    )
    question = await open_delivery(db, identity, peer.question_encrypted)
    if (
        not isinstance(question, str)
        or recovery_digest(actor.tenant_id, "room-peer-question", [str(target.agent.id), question])
        != peer.argument_digest
        or await checked_message_text(policy, question, direction="ingress") != question
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    runtime = await room_agent_runtime_policy(
        db, sender.agent, tenant_id=actor.tenant_id, org_id=actor.org_id
    )
    settings = await db.scalar(select(Tenant.settings).where(Tenant.id == actor.tenant_id))
    company = await tool_risk_from_settings(
        db,
        actor.tenant_id,
        settings,
        resource_key=(
            DELEGATION.key,
            agent_ref(target.agent.id, target.agent.name).key,
        ),
    )
    decision = peer_decision(
        ToolApprovalPlan("chat", settings=runtime.effective.tool_approval, company=company),
        target.agent,
        question,
    )
    if decision == "hidden":
        raise GateRejected(GateReason.POLICY_BLOCKED)
    return target, policy, question, decision


async def start_parked_peer_child(
    db: AsyncSession, actor: OrgContext, receipt_id: UUID, *, authz: AuthzService
) -> RoomAssignment:
    query = select(RoomPeerDelegation).where(
        RoomPeerDelegation.id == receipt_id,
        RoomPeerDelegation.tenant_id == actor.tenant_id,
        RoomPeerDelegation.org_id == actor.org_id,
    )
    room_id = await db.scalar(query.with_only_columns(RoomPeerDelegation.room_id))
    if room_id is None:
        raise room_not_found()
    await lock_room_command(db, actor, room_id)
    peer = (
        await db.execute(query.with_for_update().execution_options(populate_existing=True))
    ).scalar_one()
    if peer.status not in ("accepted", "waiting"):
        raise room_not_found()
    target, request, _, _ = await _question(db, actor, peer, authz)
    if peer.child_assignment_id is not None:
        child = await db.get_one(RoomAssignment, peer.child_assignment_id)
        if not child.is_current or child.room_agent_id != target.roster.id:
            raise room_not_found()
        return child
    await check_assignment_budget(db, request)
    task = RoomTask(
        id=uuid5(peer.id, "peer-child"),
        room_id=room_id,
        org_id=actor.org_id,
        tenant_id=actor.tenant_id,
        request_id=request.id,
    )
    db.add(task)
    await db.flush()
    child = await _new_attempt(
        db,
        actor,
        request,
        task,
        target.roster,
        target.agent,
        attempt_no=1,
        input_version=None,
        authz=authz,
        force_new_conversation=True,
    )
    peer.child_task_id, peer.child_assignment_id, peer.status = task.id, child.id, "waiting"
    await db.flush()
    return child


async def peer_execution_text(
    db: AsyncSession, actor: OrgContext, task: RoomTask, child: RoomAssignment, authz: AuthzService
) -> tuple[GatePolicy, UUID, ExecutionText] | None:
    peer = await db.scalar(
        select(RoomPeerDelegation).where(
            RoomPeerDelegation.child_task_id == task.id,
            RoomPeerDelegation.room_id == task.room_id,
            RoomPeerDelegation.request_id == task.request_id,
        )
    )
    if peer is None:
        return None
    if (
        peer.child_assignment_id != child.id
        or peer.status != "waiting"
        or peer.target_agent_id != child.agent_id
        or peer.target_roster_id != child.room_agent_id
        or child.input_version is not None
        or child.input_message_id is not None
        or child.supplement_id
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    _, _, policy, question = await _question(db, actor, peer, authz)
    body = f"룸 동료 에이전트가 보낸 질문입니다.\n\n{question}"
    if await checked_message_text(policy, body, direction="ingress") != body:
        raise GateRejected(GateReason.POLICY_BLOCKED)
    sender = await peer_sender(db, child.id, task.room_id)
    if sender is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return (
        policy,
        peer.id,
        ExecutionText(
            body,
            peer.argument_digest,
            policy.version,
            peer.policy_digest,
            policy.detector_version,
            (child.agent_id,),
            True,
            sender,
        ),
    )


async def recheck_peer_child(
    db: AsyncSession, actor: OrgContext, assignment: RoomAssignment, authz: AuthzService
) -> None:
    peer = await db.scalar(
        select(RoomPeerDelegation).where(
            RoomPeerDelegation.child_task_id == assignment.task_id,
            RoomPeerDelegation.request_id == assignment.request_id,
            RoomPeerDelegation.room_id == assignment.room_id,
        )
    )
    if peer is None:
        return
    if (
        peer.child_assignment_id != assignment.id
        or peer.status != "waiting"
        or peer.target_roster_id != assignment.room_agent_id
        or peer.target_agent_id != assignment.agent_id
    ):
        raise room_not_found()
    await _question(db, actor, peer, authz)
