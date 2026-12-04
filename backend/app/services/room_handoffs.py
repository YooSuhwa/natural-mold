"""Resolve exactly the published predecessor authorized by the original Room requester."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.tool_modes import DELEGATION
from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.room_execution_actor import load_room_work_actor, require_room_writable
from app.authz.room_peer_sender import ROOM_HANDOFF, RoomPeerSender
from app.authz.service import AuthzService
from app.chat_recovery.identity import recovery_digest
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_message_source import ExecutionText
from app.conversation_gate.room_text import read_room_text_policy
from app.conversation_gate.stream_text import checked_message_text
from app.guardrails.policy import tool_risk_from_settings
from app.models.organization import Tenant
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_command import RoomWorkCommand
from app.schemas.room_handoff import RoomHandoff
from app.services.room_result_grade import latest_room_result_run
from app.services.room_result_projection import resolve_public_result_reply
from app.services.room_work_command_scope import stale
from app.tools.keys import agent_ref

_PURPOSES = {
    "investigate": "지정된 결과의 근거를 조사해 주세요.",
    "draft": "지정된 결과를 사용해 초안을 작성해 주세요.",
    "review": "지정된 결과를 검토하고 최종 의견을 작성해 주세요.",
    "aggregate": "지정된 결과를 취합해 최종본을 작성해 주세요.",
}


@dataclass(frozen=True, slots=True)
class HandoffInput:
    policy: GatePolicy
    source: ExecutionText
    progress_digest: str


async def handoff_command(db: AsyncSession, assignment: RoomAssignment) -> RoomWorkCommand | None:
    if assignment.attempt_no < 2 or assignment.input_version is not None:
        return None
    command = await db.scalar(
        select(RoomWorkCommand).where(
            RoomWorkCommand.result_assignment_id == assignment.id,
            RoomWorkCommand.status == "applied",
            RoomWorkCommand.operation == "reassign",
            RoomWorkCommand.room_id == assignment.room_id,
            RoomWorkCommand.task_id == assignment.task_id,
            RoomWorkCommand.request_id == assignment.request_id,
            RoomWorkCommand.tenant_id == assignment.tenant_id,
            RoomWorkCommand.org_id == assignment.org_id,
            RoomWorkCommand.target_agent_id == assignment.agent_id,
        )
    )
    return command if command and "handoff" in command.snapshot else None


async def visible_handoff(
    db: AsyncSession, actor: OrgContext, assignment: RoomAssignment, authz: AuthzService
) -> RoomHandoff | None:
    command = await handoff_command(db, assignment)
    if command is None or command.actor_user_id != actor.user_id:
        return None
    handoff = RoomHandoff.model_validate(command.snapshot["handoff"])
    for ref in (handoff, *handoff.materials):
        result = await resolve_public_result_reply(
            db, actor, assignment.room_id, ref.result_id, authz=authz
        )
        if result is None or result.version != ref.version or result.audience != "room":
            return None
        if ref is handoff and result.assignment_id != command.expected_assignment_id:
            return None
    return handoff


async def checked_handoff(
    db: AsyncSession,
    actor: OrgContext,
    request: RoomRequest,
    previous: RoomAssignment,
    target_id: UUID,
    handoff: RoomHandoff,
    authz: AuthzService,
) -> HandoffInput:
    if (
        (request.requester_user_id, request.tenant_id, request.org_id, request.room_id, request.id)
        != (actor.user_id, actor.tenant_id, actor.org_id, previous.room_id, previous.request_id)
        or previous.status != "completed"
        or previous.hold_reason
    ):
        raise room_not_found()
    target = await load_room_work_actor(db, actor, request.room_id, target_id, authz)
    require_room_writable(target)
    if target.period.id != request.member_period_id:
        raise room_not_found()
    ref = agent_ref(target_id, target.agent.name)
    settings = await db.scalar(select(Tenant.settings).where(Tenant.id == actor.tenant_id))
    company = await tool_risk_from_settings(
        db, actor.tenant_id, settings, resource_key=(DELEGATION.key, ref.key)
    )
    if company and (company.switched_off(DELEGATION) or company.switched_off(ref)):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    projected = await resolve_public_result_reply(
        db, actor, request.room_id, handoff.result_id, authz=authz
    )
    if projected is None or (
        projected.version,
        projected.assignment_id,
        projected.request_id,
        projected.status,
    ) != (handoff.version, previous.id, request.id, "published"):
        raise room_not_found()
    result = await db.get_one(RoomAssignmentResult, handoff.result_id)
    if not await latest_room_result_run(db, previous, result.run_id):
        raise stale()
    policy = await read_room_text_policy(db, actor.tenant_id)
    bodies = [projected.body]
    for reference in sorted(handoff.materials, key=lambda material: material.result_id):
        material = await resolve_public_result_reply(
            db, actor, request.room_id, reference.result_id, authz=authz
        )
        if material is None or (material.version, material.status, material.audience) != (
            reference.version,
            "published",
            "room",
        ):
            raise room_not_found()
        bodies.append(material.body)
    body = "\n\n".join([_PURPOSES[handoff.purpose], *bodies])
    if await checked_message_text(policy, body, direction="ingress") != body:
        raise GateRejected(GateReason.POLICY_BLOCKED)
    digest = recovery_digest(
        actor.tenant_id, "room-handoff-content", [handoff.purpose, *sorted(bodies)]
    )
    source = ExecutionText(
        body,
        digest,
        policy.version,
        room_policy_semantic_digest(policy),
        policy.detector_version,
        (target_id,),
        True,
        RoomPeerSender(previous.task_id, result.run_id, result.conversation_id, ROOM_HANDOFF),
    )
    return HandoffInput(policy, source, digest)


async def handoff_input(
    db: AsyncSession,
    actor: OrgContext,
    assignment: RoomAssignment,
    command: RoomWorkCommand,
    authz: AuthzService,
) -> HandoffInput:
    if (
        command.expected_assignment_id is None
        or command.actor_user_id != actor.user_id
        or assignment.supplement_id
    ):
        raise room_not_found()
    previous = await db.get_one(RoomAssignment, command.expected_assignment_id)
    if previous.task_id != assignment.task_id or previous.attempt_no + 1 != assignment.attempt_no:
        raise stale()
    request = await db.get_one(RoomRequest, assignment.request_id)
    handoff = RoomHandoff.model_validate(command.snapshot.get("handoff"))
    current = await checked_handoff(
        db, actor, request, previous, assignment.agent_id, handoff, authz
    )
    if current.progress_digest != command.snapshot.get("handoff_digest"):
        raise GateRejected(GateReason.STALE_POLICY)
    from app.services.room_work_consent import recheck_room_command_consent

    await recheck_room_command_consent(db, actor, command, authz=authz)
    return current
