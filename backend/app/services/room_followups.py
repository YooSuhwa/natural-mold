"""Protected original-requester supplements for an existing Room task."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.room_execution_actor import load_room_work_actor, require_room_writable
from app.authz.room_work_audience import RoomPostAudience, require_room_work_audience
from app.authz.service import AuthzService
from app.conversation_gate.room_delivery import (
    check_room_control_input,
    room_policy_semantic_digest,
)
from app.conversation_gate.room_text import (
    AdmittedRoomText,
    RoomTextScope,
    admitted_room_text,
    admitted_room_text_digest,
    inspect_room_text,
    read_room_text_policy,
    room_text_commands_available,
)
from app.exceptions import ConflictError
from app.models.agent import Agent
from app.models.room_journal import RoomCommandReceipt, RoomMessageVersion
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest
from app.models.room_work_command import RoomWorkCommand
from app.schemas.room_followup import RoomFollowup
from app.services.room_followup_active import next_followup_sequence, queued_followup_available
from app.services.room_journal import append_event
from app.services.room_work import assignment_policy_current
from app.services.room_work_command_scope import TERMINAL, stale
from app.services.room_work_commands import apply_room_work_command

if TYPE_CHECKING:
    from app.services.room_followup_steer import RoomSteerTarget

type Placement = Literal["next_attempt", "queued", "running", "held"]


@dataclass(frozen=True, slots=True)
class _Source:
    attempt: RoomAssignment
    request: RoomRequest
    message: RoomMessage


@dataclass(frozen=True, slots=True)
class _Delivery:
    placement: Placement
    steer: RoomSteerTarget | None = None


@dataclass(frozen=True, slots=True)
class PreparedRoomFollowup:
    proof: AdmittedRoomText
    # Compare placement and the actual graph checkpoint again after detached inspection.
    delivery: _Delivery


def _unavailable() -> ConflictError:
    return ConflictError(
        "ROOM_FOLLOWUP_UNAVAILABLE", "현재 회차에서는 보충 지시를 받을 수 없습니다."
    )


async def _source(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService | None,
    room_id: UUID,
    command: RoomFollowup,
    *,
    retained: bool,
) -> _Source:
    row = (
        await db.execute(
            select(RoomAssignment, RoomRequest, RoomMessage)
            .join(RoomRequest, RoomRequest.id == RoomAssignment.request_id)
            .join(RoomMessage, RoomMessage.id == RoomRequest.message_id)
            .where(
                RoomAssignment.id == command.assignment_id,
                RoomRequest.requester_user_id == actor.user_id,
                RoomMessage.author_user_id == actor.user_id,
                *(
                    model.tenant_id == actor.tenant_id
                    for model in (RoomAssignment, RoomRequest, RoomMessage)
                ),
                *(
                    model.org_id == actor.org_id
                    for model in (RoomAssignment, RoomRequest, RoomMessage)
                ),
                *(model.room_id == room_id for model in (RoomAssignment, RoomRequest, RoomMessage)),
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        raise room_not_found()
    attempt, request, message = row
    post = await require_room_work_audience(
        db, actor, room_id, RoomPostAudience(message.id), authz=authz
    )
    state = await load_room_work_actor(
        db, actor, room_id, attempt.agent_id, authz or current_authz(), include_policy=False
    )
    if (
        state.period.id != request.member_period_id
        or state.period.id != post.member_period_id
        or state.roster.id != attempt.room_agent_id
    ):
        raise room_not_found()
    if not retained:
        require_room_writable(state)
        if not await assignment_policy_current(
            db, attempt, state.agent, requester_user_id=actor.user_id
        ):
            raise stale()
    return _Source(attempt, request, message)


async def authorize_room_followup(
    db: AsyncSession, actor: OrgContext, authz: AuthzService, room_id: UUID, command: RoomFollowup
) -> UUID:
    # Retained receipts stay available only to the same continuously authorized requester.
    return (
        await _source(db, actor, authz, room_id, command, retained=True)
    ).request.member_period_id


async def _delivery(
    db: AsyncSession,
    actor: OrgContext,
    attempt: RoomAssignment,
    *,
    authz: AuthzService | None,
    lock: bool,
) -> _Delivery | None:
    if (
        not room_text_commands_available()
        or not attempt.is_current
        or attempt.hold_reason is not None
        or attempt.wait_reason in {"result_unknown", "stop", "reassignment"}
    ):
        return None
    if not attempt.input_message_id or not attempt.input_version:
        return None
    visible = await db.scalar(
        select(RoomMessageVersion.id)
        .where(
            ~select(RoomRequest.id)
            .where(
                RoomRequest.id == attempt.request_id, RoomRequest.automation_event_id.is_not(None)
            )
            .exists()
        )
        .join(
            RoomMessage,
            (RoomMessageVersion.message_id == RoomMessage.id)
            & (RoomMessageVersion.room_id == RoomMessage.room_id)
            & (RoomMessageVersion.version == RoomMessage.current_version),
        )
        .where(
            RoomMessage.id == attempt.input_message_id,
            RoomMessage.room_id == attempt.room_id,
            RoomMessageVersion.state.in_(("posted", "edited")),
            RoomMessageVersion.receipt_id.is_not(None),
        )
    )
    if visible is None:
        return None
    pending = await db.scalar(
        select(RoomWorkCommand.id)
        .where(
            RoomWorkCommand.task_id == attempt.task_id,
            RoomWorkCommand.status.in_(("stopping", "ready", "held")),
        )
        .limit(1)
    )
    if pending is not None:
        return None
    if attempt.status in TERMINAL:
        return _Delivery("next_attempt")
    if await queued_followup_available(db, attempt):
        return _Delivery("queued")
    from app.services.room_followup_steer import room_steer_target

    steer = await room_steer_target(db, actor, attempt, authz=authz, lock=lock)
    return _Delivery(steer.placement, steer) if steer is not None else None


async def followup_placement(
    db: AsyncSession, actor: OrgContext, attempt: RoomAssignment, *, authz: AuthzService | None
) -> Placement | None:
    """The timeline calls this only after independently authorizing the exact requester."""
    delivery = await _delivery(db, actor, attempt, authz=authz, lock=False)
    if delivery is None:
        return None
    agent = await db.scalar(
        select(Agent)
        .where(
            Agent.id == attempt.agent_id,
            Agent.org_id == actor.org_id,
            Agent.tenant_id == actor.tenant_id,
        )
        .options(load_only(Agent.id, Agent.user_id, Agent.identity_mode))
    )
    if agent is None or not await assignment_policy_current(
        db, attempt, agent, requester_user_id=actor.user_id
    ):
        return None
    return delivery.placement


async def _scope(
    db: AsyncSession,
    actor: OrgContext,
    source: _Source,
    command: RoomFollowup,
    delivery: _Delivery,
    supplement_id: UUID,
    digest: str,
) -> RoomTextScope:
    attempt, request, message = source.attempt, source.request, source.message
    return RoomTextScope(
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        actor_user_id=actor.user_id,
        member_period_id=request.member_period_id,
        room_id=attempt.room_id,
        command_id=command.client_request_id,
        command_digest=digest,
        operation="followup",
        target_id=supplement_id,
        target_version=1,
        audience="requester",
        thread_id=message.thread_id,
        target_agent_ids=(attempt.agent_id,),
        request_id=request.id,
        task_id=attempt.task_id,
        assignment_id=attempt.id,
        attempt_no=attempt.attempt_no,
        followup_placement=delivery.placement,
        followup_target_digest=delivery.steer.scope_fields()["followup_target_digest"]
        if delivery.steer
        else None,
        followup_sequence=await next_followup_sequence(db, attempt),
    )


async def prepare_room_followup(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomFollowup,
    *,
    command_digest: str,
) -> PreparedRoomFollowup:
    from app.conversation_gate.room_text import require_room_control_workers

    source = await _source(db, actor, authz, room_id, command, retained=False)
    if not source.attempt.is_current:
        raise stale()
    policy = await read_room_text_policy(db, actor.tenant_id)
    delivery = await _delivery(db, actor, source.attempt, authz=authz, lock=False)
    if delivery is None:
        raise _unavailable()
    scope = await _scope(db, actor, source, command, delivery, uuid4(), command_digest)
    await db.rollback()
    await require_room_control_workers()
    proof = await inspect_room_text(scope, policy, command.text)
    return PreparedRoomFollowup(proof, delivery)


async def apply_room_followup(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomFollowup,
    prepared: PreparedRoomFollowup,
    receipt: RoomCommandReceipt,
) -> dict[str, object]:
    from app.models.room_supplement import RoomSupplement

    source = await _source(db, actor, authz, room_id, command, retained=False)
    attempt = source.attempt
    if not attempt.is_current or attempt.input_version is None:
        raise stale()
    await check_room_control_input(
        db,
        source.message,
        actor=actor,
        agent_id=attempt.agent_id,
        authz=authz,
        command_id=command.client_request_id,
        version=attempt.input_version,
    )
    delivery = await _delivery(db, actor, attempt, authz=authz, lock=True)
    if not delivery or delivery != prepared.delivery:
        raise stale()
    scope = await _scope(
        db, actor, source, command, delivery, prepared.proof.scope.target_id, receipt.request_digest
    )
    if scope != prepared.proof.scope:
        raise stale()
    text = await admitted_room_text(db, scope, prepared.proof)
    policy = prepared.proof.policy
    if delivery.placement == "queued":
        from app.services.room_followup_active import check_queued_followup_size

        await check_queued_followup_size(db, attempt, text)
    supplement = RoomSupplement(
        id=scope.target_id,
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        room_id=room_id,
        request_id=attempt.request_id,
        task_id=attempt.task_id,
        assignment_id=attempt.id,
        requester_user_id=actor.user_id,
        member_period_id=scope.member_period_id,
        receipt_id=receipt.id,
        body=text,
        body_digest=admitted_room_text_digest(scope, prepared.proof),
        policy_version=policy.version,
        detector_version=policy.detector_version,
        policy_semantic_digest=room_policy_semantic_digest(policy),
        placement=delivery.placement,
        sequence_no=scope.followup_sequence,
        **(delivery.steer.supplement_fields() if delivery.steer else {}),
    )
    db.add(supplement)
    await db.flush()
    work_status, assignment_id = "waiting", attempt.id
    if delivery.placement == "next_attempt":
        rotated = await apply_room_work_command(
            db,
            actor,
            room_id,
            attempt.task_id,
            expected_assignment_id=attempt.id,
            operation="followup",
            client_request_id=command.client_request_id,
            supplement_id=supplement.id,
            authz=authz,
        )
        if rotated.assignment_id is None:
            raise stale()
        work_status, assignment_id = rotated.status, rotated.assignment_id
    elif delivery.placement == "held":
        work_status = "held"
    await append_event(
        db,
        actor,
        room_id=room_id,
        origin_kind="command",
        origin_id=receipt.id,
        ordinal=0,
        frame=0,
        kind="supplement.accepted",
        audience="requester",
        recipient_user_id=actor.user_id,
        policy_version=policy.version,
        request_id=attempt.request_id,
        assignment_id=attempt.id,
    )
    return {
        "requestId": str(attempt.request_id),
        "taskId": str(attempt.task_id),
        "assignmentId": str(assignment_id),
        "workStatus": work_status,
    }
