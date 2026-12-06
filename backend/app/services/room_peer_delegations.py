"""Admit a Room peer question on behalf of its currently executing assignment."""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace
from typing import Literal
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.tool_modes import DELEGATION, ToolApprovalPlan
from app.authz.organization_execution_gateway import acquire_execution_proof, prepare_delivery_key
from app.authz.room_access import room_not_found
from app.authz.room_execution_actor import load_room_work_actor, require_room_writable
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import recheck_room_execution
from app.authz.service import AuthzService
from app.chat_recovery.fence import current_run_fence
from app.chat_recovery.identity import recovery_digest
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text, is_private_egress_identifier
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_model_supplements import lock_room_dispatch_owner
from app.conversation_gate.room_question_fields import (
    MAX_QUESTION_CHARS,
    room_question_runtime_enabled,
)
from app.conversation_gate.room_text import recheck_room_policy
from app.conversation_gate.stream_text import checked_message_text
from app.conversation_runs.room_controls import supports_room_controls
from app.guardrails.pinning import admission_policy_for_run
from app.guardrails.policy import tool_risk_from_settings
from app.models.agent import Agent
from app.models.organization import Tenant
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment, RoomRequest
from app.security.ag_ui_delivery_envelope import DeliveryIdentity, admit_private_delivery
from app.services.room_work_budget import check_assignment_budget
from app.tools.keys import agent_ref

_CALL_ID = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.:-]{0,199}")
_MAX_DEPTH = 2


def peer_decision(
    plan: ToolApprovalPlan, agent: Agent, question: str
) -> Literal["hidden", "ask", "auto"]:
    target = agent_ref(agent.id, agent.name)
    if plan.company and (
        plan.company.switched_off(DELEGATION) or plan.company.switched_off(target)
    ):
        return "hidden"
    return plan.decide_child(target).for_arguments(
        {
            "subagent_type": agent.runtime_name,
            "description": question,
            "target_agent_id": str(agent.id),
            "question": question,
        }
    )


async def peer_ancestry(db: AsyncSession, room: RoomExecutionContext) -> tuple[UUID, ...]:
    """Return the sender followed by its ancestors, stopping at the delegation limit."""
    task_id = room.task_id
    agents = [room.agent_id]
    for _ in range(_MAX_DEPTH):
        parent = (
            await db.execute(
                select(RoomAssignment.task_id, RoomAssignment.agent_id)
                .join(
                    RoomPeerDelegation, RoomPeerDelegation.parent_assignment_id == RoomAssignment.id
                )
                .where(
                    RoomPeerDelegation.child_task_id == task_id,
                    RoomPeerDelegation.room_id == room.room_id,
                    RoomPeerDelegation.request_id == room.request_id,
                )
            )
        ).one_or_none()
        if parent is None:
            break
        task_id = parent.task_id
        agents.append(parent.agent_id)
    return tuple(agents)


def allowed_peer_target(ancestry: tuple[UUID, ...], target_id: UUID) -> bool:
    return len(ancestry) <= _MAX_DEPTH and target_id not in ancestry


async def admit_peer_question(
    db: AsyncSession,
    room: RoomExecutionContext,
    policy: GatePolicy,
    plan: ToolApprovalPlan,
    *,
    target_id: UUID,
    call_id: str,
    question: str,
    authz: AuthzService,
) -> RoomPeerDelegation:
    """Caller commits the sealed receipt; dispatch can only consume an accepted receipt."""
    audit = plan.audit
    if (
        room.automation_event_id is not None
        or room.access != "execute"
        or room.run_id is None
        or not supports_room_controls(room.control_version)
        or plan.path != "chat"
        or audit is None
        or (audit.tenant_id, audit.org_id, audit.user_id, audit.agent_id)
        != (room.tenant_id, room.org_id, room.user_id, str(room.agent_id))
        or audit.thread_id != str(room.conversation_id)
        or not room_question_runtime_enabled(policy)
        or policy.tenant_id != room.tenant_id
        or not _CALL_ID.fullmatch(call_id)
        or is_private_egress_identifier(call_id)
        or not question.strip()
        or len(question) > MAX_QUESTION_CHARS
        or "\x00" in question
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    await inspect_text(policy, call_id, identifier="runtime", direction="egress")
    checked = await checked_message_text(policy, question, direction="egress")
    if checked != question:
        raise GateRejected(GateReason.POLICY_BLOCKED)
    await recheck_room_execution(db, room, authz=authz, before_tool=True)
    target = await load_room_work_actor(
        db, room, room.room_id, target_id, authz, include_policy=False
    )
    require_room_writable(target)
    await prepare_delivery_key(db, room)
    await acquire_execution_proof(db, room)
    fresh = await load_room_work_actor(
        db, room, room.room_id, target_id, authz, local_only=True, include_policy=False
    )
    require_room_writable(fresh)
    if (target.authz_epoch, target.roster.id, target.period.id) != (
        fresh.authz_epoch,
        fresh.roster.id,
        room.member_period_id,
    ) or fresh.period.id != room.member_period_id:
        raise room_not_found()
    run = await lock_room_dispatch_owner(db, room, current_run_fence())
    assignment = await db.get_one(RoomAssignment, room.assignment_id, populate_existing=True)
    from app.services.room_collaboration import planned_step

    if await planned_step(db, room.request_id, room.assignment_id):
        raise room_not_found()
    if (
        run.cancel_requested_at is not None
        or not assignment.is_current
        or assignment.status != "running"
        or assignment.wait_reason
        or assignment.hold_reason
    ):
        raise room_not_found()
    await recheck_room_policy(db, room.tenant_id, policy)
    pin = admission_policy_for_run(run.metadata_json, room.tenant_id)
    if pin is None or room_policy_semantic_digest(pin) != room_policy_semantic_digest(policy):
        raise GateRejected(GateReason.STALE_POLICY)
    settings = await db.scalar(select(Tenant.settings).where(Tenant.id == room.tenant_id))
    live = replace(
        plan,
        company=await tool_risk_from_settings(
            db,
            room.tenant_id,
            settings,
            resource_key=(DELEGATION.key, agent_ref(target_id, fresh.agent.name).key),
        ),
    )
    decisions = (
        peer_decision(plan, fresh.agent, checked),
        peer_decision(live, fresh.agent, checked),
    )
    if "hidden" in decisions:
        raise GateRejected(GateReason.POLICY_BLOCKED)
    ancestry = await peer_ancestry(db, room)
    if not allowed_peer_target(ancestry, target_id):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    call_digest = hashlib.sha256(call_id.encode("ascii")).hexdigest()
    receipt_id = uuid5(room.assignment_id, f"peer-question:{call_digest}")
    digest = recovery_digest(room.tenant_id, "room-peer-question", [str(target_id), checked])
    from app.services.room_peer_summary import public_peer_origin

    automatic = all(
        layer.decide_child(agent_ref(target_id, fresh.agent.name)).kind == "auto"
        for layer in (plan, live)
    )
    public_summary = (
        automatic
        and fresh.agent.identity_mode == "fixed"
        and await public_peer_origin(db, assignment, run.id)
    )
    existing = await db.get(RoomPeerDelegation, receipt_id)
    if existing is not None:
        if (
            existing.parent_run_id != room.run_id
            or existing.argument_digest != digest
            or existing.target_roster_id != fresh.roster.id
            or existing.policy_digest != room_policy_semantic_digest(policy)
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        if existing.status not in ("accepted", "approval") or existing.child_task_id is not None:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        # The original call can be replayed by a new owner before the interrupt is durable.
        # Ownership of this same run was already checked while holding its current fence.
        existing.owner_generation = run.owner_generation
        existing.public_summary = existing.public_summary and public_summary
        existing.public_question = existing.public_question and existing.public_summary
        if "ask" in decisions and existing.status == "accepted":
            existing.status = "approval"
        return existing
    request = await db.get_one(RoomRequest, room.request_id)
    await check_assignment_budget(db, request)
    identity = DeliveryIdentity(
        room.tenant_id,
        room.org_id,
        room.user_id,
        room.conversation_id,
        str(receipt_id),
        room.run_id,
        "room",
        room.assignment_id,
        str(target_id),
        "room_peer_delegations.question.v1",
    )
    row = RoomPeerDelegation(
        id=receipt_id,
        tenant_id=room.tenant_id,
        org_id=room.org_id,
        room_id=room.room_id,
        request_id=room.request_id,
        parent_task_id=room.task_id,
        parent_assignment_id=room.assignment_id,
        parent_run_id=room.run_id,
        owner_generation=run.owner_generation,
        target_roster_id=fresh.roster.id,
        target_agent_id=target_id,
        depth=len(ancestry),
        public_summary=public_summary,
        public_question=public_summary,
        call_digest=call_digest,
        argument_digest=digest,
        policy_digest=room_policy_semantic_digest(policy),
        question_encrypted=await admit_private_delivery(db, identity, checked),
        status="approval" if "ask" in decisions else "accepted",
    )
    db.add(row)
    await db.flush()
    return row
