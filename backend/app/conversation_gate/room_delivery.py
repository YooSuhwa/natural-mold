"""Restore an assignment's sanitized room input inside its authorized transaction."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Final
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.room_access import rooms_multiplayer
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_work_provenance_scope import room_execution_period
from app.authz.service import AuthzService
from app.conversation_gate.admission_versions import recheck_detector_version
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import GatePolicy, read_admission_policy
from app.guardrails.templates import parse_ref
from app.models.conversation_run_input import ConversationRunInput, JsonValue
from app.models.guardrail_template import GuardrailTemplate
from app.models.room import RoomMemberPeriod
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest, RoomTask
from app.models.room_work_command import RoomWorkCommand
from app.models.room_work_execution import RoomDelivery
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.conversation_run_queue_persistence import EnqueuedConversationInput

# The synthetic execution stage has no public message producer. Its closed vocabulary
# cannot admit user-supplied text even when a company has disabled ordinary web inspection.
ROOM_ASSIGNMENT_FIXTURE_TEXT: Final = "Synthetic room assignment."


def room_policy_semantic_digest(policy: GatePolicy) -> str:
    """Pin every protection option independently of unrelated company settings updates."""
    # Use the same engine revision and canonical settings as ordinary gate pins.
    return replace(policy, tenant_etag="").version


def room_message_digest(message: RoomMessage) -> str:
    return ag_ui_request_digest(
        {
            "purpose": "room.assignment.message.v1",
            "tenant": str(message.tenant_id),
            "org": str(message.org_id),
            "room": str(message.room_id),
            "message": str(message.id),
            "thread": str(message.thread_id),
            "author": str(message.author_user_id),
            "period": str(message.member_period_id),
            "targets": message.target_agent_ids,
            "request_key": message.client_request_id,
            "body": message.body,
            "policy": message.policy_version,
            "protection": message.policy_semantic_digest,
            "detector": message.detector_version,
        }
    )


async def require_admitted_room_message(
    db: AsyncSession,
    message: RoomMessage,
    *,
    actor: OrgContext,
    agent_ids: Sequence[UUID],
    authz: AuthzService | None = None,
) -> GatePolicy:
    """Revalidate the first write's exact scope, value and policy, after the room lock."""
    return await _message_policy(db, message, actor, agent_ids, authz, command_id=None)


async def check_deferred_room_message(
    db: AsyncSession,
    request: RoomRequest,
    command: RoomWorkCommand,
    actor: OrgContext,
    authz: AuthzService | None,
) -> None:
    """Check the original input before a waiting command changes the previous attempt."""
    if (
        command.status not in {"held", "ready"}
        or command.request_id != request.id
        or command.room_id != request.room_id
        or command.actor_user_id != request.requester_user_id
        or (request.tenant_id, request.org_id, request.requester_user_id)
        != (actor.tenant_id, actor.org_id, actor.user_id)
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    message = await db.scalar(
        select(RoomMessage).where(
            RoomMessage.id == request.message_id,
            RoomMessage.room_id == request.room_id,
            RoomMessage.member_period_id == request.member_period_id,
            RoomMessage.tenant_id == actor.tenant_id,
            RoomMessage.org_id == actor.org_id,
        )
    )
    if message is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    await _message_policy(
        db, message, actor, _original_targets(message), authz, command_id=command.id
    )


def _original_targets(message: RoomMessage) -> list[UUID]:
    try:
        return [UUID(item) for item in message.target_agent_ids]
    except (ValueError, TypeError, AttributeError):
        raise GateRejected(GateReason.INVALID_ADMISSION) from None


async def _message_policy(
    db: AsyncSession,
    message: RoomMessage,
    actor: OrgContext,
    agent_ids: Sequence[UUID],
    authz: AuthzService | None,
    *,
    command_id: UUID | None,
) -> GatePolicy:
    if (
        (message.tenant_id, message.org_id, message.author_user_id)
        != (actor.tenant_id, actor.org_id, actor.user_id)
        or message.member_period_id is None
        or message.body != ROOM_ASSIGNMENT_FIXTURE_TEXT
        or not re.fullmatch(r"[0-9a-f]{64}", message.policy_version or "")
        or len(set(agent_ids)) != len(agent_ids)
        or sorted(str(agent) for agent in agent_ids) != message.target_agent_ids
        or message.body_digest != room_message_digest(message)
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    period = await db.scalar(
        room_execution_period(
            actor, message.room_id, multiplayer=rooms_multiplayer(authz or current_authz())
        )
        .where(RoomMemberPeriod.id == message.member_period_id)
        .with_for_update(read=True)
    )
    if period is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    policy = await read_admission_policy(db, actor.tenant_id)
    semantics = room_policy_semantic_digest(policy)
    if message.detector_version != policy.detector_version or (
        message.policy_semantic_digest is not None and message.policy_semantic_digest != semantics
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    if message.policy_version != policy.version and not (
        command_id is not None and message.policy_semantic_digest == semantics
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    await recheck_detector_version(db, policy)
    ref = parse_ref(policy.template_ref) if policy.template_ref else None
    if ref and ref[0] == "company":
        revision = await db.scalar(
            select(GuardrailTemplate.published_version)
            .where(
                GuardrailTemplate.id == UUID(ref[1]),
                GuardrailTemplate.tenant_id == actor.tenant_id,
                GuardrailTemplate.status == "published",
            )
            .with_for_update(read=True)
        )
        if revision is None or revision != policy.published_version:
            raise GateRejected(GateReason.STALE_POLICY)
    if policy.mode != "off" and await inspect_text(policy, message.body) != message.body:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return policy


@dataclass(frozen=True, slots=True)
class _DeliveryValue:
    delivery: RoomDelivery
    payload: dict[str, JsonValue]
    policy: GatePolicy
    digest: str


async def _recipient_command(
    db: AsyncSession,
    actor: OrgContext,
    assignment: RoomAssignment,
    task: RoomTask,
    initial_targets: Sequence[UUID],
    authz: AuthzService,
) -> UUID | None:
    if assignment.attempt_no == 1 and task.initial_room_agent_id is not None:
        if (
            task.initial_room_agent_id != assignment.room_agent_id
            or assignment.agent_id not in initial_targets
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        return None
    previous = None
    if assignment.attempt_no > 1:
        previous = await db.scalar(
            select(RoomAssignment.id).where(
                RoomAssignment.task_id == assignment.task_id,
                RoomAssignment.request_id == assignment.request_id,
                RoomAssignment.room_id == assignment.room_id,
                RoomAssignment.attempt_no == assignment.attempt_no - 1,
            )
        )
        if previous is None:
            raise GateRejected(GateReason.INVALID_ADMISSION)
    from app.services.room_work_authorization import authorizing_command_query
    from app.services.room_work_consent import recheck_room_command_consent

    command = await db.scalar(
        authorizing_command_query(
            tenant_id=assignment.tenant_id,
            org_id=assignment.org_id,
            room_id=assignment.room_id,
            request_id=assignment.request_id,
            task_id=assignment.task_id,
            requester_id=actor.user_id,
            agent_id=assignment.agent_id,
            previous_id=previous,
            result_id=assignment.id,
        ).with_for_update(read=True)
    )
    if command is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    await recheck_room_command_consent(db, actor, command, authz=authz)
    return command.id


async def assignment_message_policy(
    db: AsyncSession,
    actor: OrgContext,
    assignment: RoomAssignment,
    task: RoomTask,
    message: RoomMessage,
    authz: AuthzService,
) -> tuple[GatePolicy, UUID | None]:
    """Recheck the stored input and the consent for this target under the room lock."""
    targets = _original_targets(message)
    command_id = await _recipient_command(db, actor, assignment, task, targets, authz)
    policy = await _message_policy(db, message, actor, targets, authz, command_id=command_id)
    return policy, command_id


async def _delivery_value(
    db: AsyncSession, context: RoomExecutionContext, delivery_id: UUID
) -> _DeliveryValue:
    from app.authz.organization_execution_gateway import lock_room_command, room_command_held
    from app.authz.room_execution_scope import recheck_room_execution_locked, room_preflight_authz

    if not isinstance(context, RoomExecutionContext) or context.access != "execute":
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if not room_command_held(
        db, context.room_id, tenant_id=context.tenant_id, org_id=context.org_id
    ):
        await lock_room_command(db, context, context.room_id)
    await recheck_room_execution_locked(db, context)
    scoped = (context.tenant_id, context.org_id, context.room_id)
    rows = (
        await db.execute(
            select(RoomDelivery, RoomAssignment, RoomTask, RoomMessage)
            .join(RoomAssignment, RoomAssignment.id == RoomDelivery.assignment_id)
            .join(RoomTask, RoomTask.id == RoomAssignment.task_id)
            .join(RoomRequest, RoomRequest.id == RoomAssignment.request_id)
            .join(RoomMessage, RoomMessage.id == RoomRequest.message_id)
            .where(
                RoomDelivery.id == delivery_id,
                RoomDelivery.tenant_id == context.tenant_id,
                RoomDelivery.org_id == context.org_id,
                RoomDelivery.room_id == context.room_id,
                RoomDelivery.request_id == context.request_id,
                RoomDelivery.task_id == context.task_id,
                RoomAssignment.id == context.assignment_id,
                RoomAssignment.binding_id == context.binding_id,
                RoomAssignment.room_agent_id == context.room_agent_id,
                RoomAssignment.agent_id == context.agent_id,
                RoomAssignment.attempt_no == context.attempt_no,
                RoomAssignment.is_current.is_(True),
                RoomRequest.requester_user_id == context.user_id,
                RoomRequest.member_period_id == context.member_period_id,
                RoomMessage.member_period_id == context.member_period_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if rows is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    delivery, assignment, task, message = rows
    if (
        (message.tenant_id, message.org_id, message.room_id) != scoped
        or (assignment.tenant_id, assignment.org_id, assignment.room_id) != scoped
        or assignment.task_id != context.task_id
        or (assignment.policy_version, assignment.policy_hash)
        != (context.policy_version, context.policy_hash)
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if delivery.status == "accepted":
        if (delivery.binding_id, delivery.conversation_id, delivery.input_id) != (
            context.binding_id,
            context.conversation_id,
            delivery.id,
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)
    elif (
        delivery.status != "pending"
        or assignment.status != "running"
        or assignment.wait_reason
        or any(
            (
                delivery.binding_id,
                delivery.conversation_id,
                delivery.input_id,
                delivery.input_digest,
            )
        )
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    policy, command_id = await assignment_message_policy(
        db, context, assignment, task, message, room_preflight_authz(db, context)
    )
    payload: dict[str, JsonValue] = {
        "messages": [{"role": "user", "id": str(delivery.id), "content": message.body}]
    }
    digest = ag_ui_request_digest(
        {
            "purpose": "room.assignment.inbox.chat.v1",
            "origin": message.body_digest,
            "command": str(command_id) if command_id is not None else None,
            "gate_revision": policy.version,
            "tenant": str(context.tenant_id),
            "org": str(context.org_id),
            "room": str(context.room_id),
            "request": str(context.request_id),
            "task": str(context.task_id),
            "attempt": str(context.assignment_id),
            "attempt_no": context.attempt_no,
            "binding": str(context.binding_id),
            "conversation": str(context.conversation_id),
            "agent": str(context.agent_id),
            "room_agent": str(context.room_agent_id),
            "actor": str(context.user_id),
            "period": str(context.member_period_id),
            "identity_mode": context.identity_mode,
            "credential_subject": str(context.credential_subject_user_id),
            "agent_owner": str(context.agent_owner_user_id),
            "runtime_revision": context.policy_version,
            "runtime_hash": context.policy_hash,
            "input": str(delivery.id),
            "delivery_key": delivery.delivery_key,
            "value": payload,
        }
    )
    if delivery.status == "accepted" and digest != delivery.input_digest:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return _DeliveryValue(delivery, payload, policy, digest)


def _check_stored_input(
    context: RoomExecutionContext, row: ConversationRunInput, value: _DeliveryValue
) -> None:
    from app.guardrails.pinning import admission_policy_for_input

    if (
        row.id != value.delivery.id
        or row.conversation_id != context.conversation_id
        or row.user_id != context.user_id
        or row.agent_id != context.agent_id
        or row.client_request_id != f"room:{row.id}"
        or row.source != "chat"
        or row.delivery_key != value.delivery.delivery_key
        or row.sender_task_id != context.task_id
        or row.input_payload != value.payload
        or row.attachment_ids != []
        or row.checkpoint_id is not None
        or row.sender_run_id is not None
        or row.sender_conversation_id is not None
        or row.image_description_admission is not None
        or row.reply_state is not None
        or admission_policy_for_input(row, context) != value.policy
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)


async def verify_room_input(
    db: AsyncSession, context: RoomExecutionContext, row: ConversationRunInput
) -> GatePolicy:
    """Rehydrate an accepted input from durable references and today's authority."""
    if (
        not isinstance(context, RoomExecutionContext)
        or row.id != context.input_id
        or row.run_id != context.run_id
        or row.status not in {"pending", "claimed"}
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    value = await _delivery_value(db, context, row.id)
    if value.delivery.status != "accepted":
        raise GateRejected(GateReason.INVALID_ADMISSION)
    stored = await db.scalar(
        select(ConversationRunInput)
        .where(
            ConversationRunInput.id == row.id,
            ConversationRunInput.conversation_id == context.conversation_id,
            ConversationRunInput.run_id == context.run_id,
            ConversationRunInput.status.in_(("pending", "claimed")),
        )
        .execution_options(populate_existing=True, autoflush=False)
    )
    if stored is not row:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    _check_stored_input(context, row, value)
    return value.policy


async def record_room_input(
    db: AsyncSession, context: RoomExecutionContext, delivery_id: UUID
) -> EnqueuedConversationInput:
    """Write exactly one input for the already locked assignment. The caller commits."""
    value = await _delivery_value(db, context, delivery_id)
    existing = await db.get(ConversationRunInput, delivery_id, populate_existing=True)
    if value.delivery.status == "accepted":
        if existing is None:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        _check_stored_input(context, existing, value)
        return EnqueuedConversationInput(existing, False)
    if existing is not None or context.input_id is not None or context.run_id is not None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    last = await db.scalar(
        select(func.max(ConversationRunInput.position)).where(
            ConversationRunInput.conversation_id == context.conversation_id
        )
    )
    inspected = value.policy.mode != "off"
    row = ConversationRunInput(
        id=delivery_id,
        conversation_id=context.conversation_id,
        user_id=context.user_id,
        agent_id=context.agent_id,
        client_request_id=f"room:{delivery_id}",
        source="chat",
        status="pending",
        priority=0,
        position=(last or 0) + 1,
        revision=1,
        input_payload=value.payload,
        attachment_ids=[],
        sender_task_id=context.task_id,
        delivery_key=value.delivery.delivery_key,
        admission_policy_version=value.policy.version,
        admission_inspection_status="complete" if inspected else "not_required",
        admission_detector_version=value.policy.detector_version if inspected else None,
        admission_policy_snapshot=value.policy.to_snapshot(),
    )
    value.delivery.input_digest = value.digest
    db.add(row)
    await db.flush()
    return EnqueuedConversationInput(row, True)
