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
from app.authz.room_peer_sender import RoomPeerSender
from app.authz.room_work_provenance_scope import room_execution_period
from app.authz.service import AuthzService
from app.conversation_gate.admission_versions import recheck_policy_dependencies
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import GatePolicy, read_admission_policy
from app.conversation_gate.room_message_source import ExecutionText, read_execution_text
from app.conversation_gate.room_text import (
    read_room_publication_policy,
    room_text_commands_available,
)
from app.models.conversation_run_input import ConversationRunInput, JsonValue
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
    source = await read_execution_text(db, message, message.current_version)
    if source.product:
        await _check_product_agents(db, actor, message.room_id, agent_ids)
    return await _message_policy(db, message, source, actor, agent_ids, authz, command_id=None)


async def check_room_retry_input(
    db: AsyncSession,
    message: RoomMessage,
    *,
    actor: OrgContext,
    agent_id: UUID,
    authz: AuthzService | None,
    command_id: UUID,
    version: int,
) -> None:
    """Accept explicit reruns only from the checked version the requester just selected."""
    if message.current_version != version:
        raise GateRejected(GateReason.STALE_POLICY)
    await check_room_control_input(
        db,
        message,
        actor=actor,
        agent_id=agent_id,
        authz=authz,
        command_id=command_id,
        version=version,
    )


async def check_room_control_input(
    db: AsyncSession,
    message: RoomMessage,
    *,
    actor: OrgContext,
    agent_id: UUID,
    authz: AuthzService | None,
    command_id: UUID,
    version: int,
    command_actor: OrgContext | None = None,
) -> None:
    """Authorize a new transition from a caller-selected, immutable product input."""
    if not room_text_commands_available():
        raise GateRejected(GateReason.ROLLOUT_PAUSED)
    source = await read_execution_text(db, message, version)
    if not source.product:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    # A manager may propose on a Room they hold. The requester still owns the input,
    # its membership period and the permission to execute any resulting assignment.
    locker = command_actor or actor
    if (locker.tenant_id, locker.org_id) != (actor.tenant_id, actor.org_id):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    await _check_product_agents(db, locker, message.room_id, [agent_id])
    await _message_policy(
        db, message, source, actor, source.agent_ids, authz, command_id=command_id
    )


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
    snapshot = command.snapshot
    version = request.input_version
    if "effective_input_version" in snapshot or "input_version" in snapshot:
        prefix = "effective_" if "effective_input_version" in snapshot else ""
        pinned_version = snapshot.get(f"{prefix}input_version")
        pinned_message = snapshot.get(f"{prefix}input_message_id")
        if pinned_version is None and pinned_message is None and request.input_version is None:
            version = None
        elif (
            type(pinned_version) is int
            and pinned_version >= 1
            and pinned_message == str(message.id)
        ):
            version = pinned_version
        else:
            raise GateRejected(GateReason.INVALID_ADMISSION)
    source = await read_execution_text(db, message, version)
    await _message_policy(
        db, message, source, actor, source.agent_ids, authz, command_id=command.id
    )


async def _check_product_agents(
    db: AsyncSession, actor: OrgContext, room_id: UUID, agent_ids: Sequence[UUID]
) -> None:
    from app.agent_runtime.room_text_surface import require_room_text_middleware
    from app.authz.organization_execution_gateway import lock_room_agent_trees
    from app.models.agent import Agent

    tree_ids = await lock_room_agent_trees(db, actor, room_id, agent_ids)
    rows = (
        await db.execute(
            select(Agent.id, Agent.middleware_configs).where(
                Agent.id.in_(tree_ids),
                Agent.org_id == actor.org_id,
                Agent.tenant_id == actor.tenant_id,
            )
        )
    ).all()
    if {row.id for row in rows} != set(tree_ids):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    for row in rows:
        require_room_text_middleware(row.middleware_configs)


async def _message_policy(
    db: AsyncSession,
    message: RoomMessage,
    source: ExecutionText,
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
        or not re.fullmatch(r"[0-9a-f]{64}", source.policy_version)
        or tuple(sorted(agent_ids)) != source.agent_ids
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
    policy = (
        await read_room_publication_policy(db, actor.tenant_id)
        if source.product
        else await read_admission_policy(db, actor.tenant_id)
    )
    semantics = room_policy_semantic_digest(policy)
    if source.detector_version != policy.detector_version or (
        source.policy_semantic_digest is not None and source.policy_semantic_digest != semantics
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    if source.policy_version != policy.version and not (
        command_id is not None and source.policy_semantic_digest == semantics
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    await recheck_policy_dependencies(db, policy)
    if (
        not source.product
        and policy.mode != "off"
        and await inspect_text(policy, source.body) != source.body
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return policy


@dataclass(frozen=True, slots=True)
class _DeliveryValue:
    delivery: RoomDelivery
    payload: dict[str, JsonValue]
    policy: GatePolicy
    digest: str
    sender: RoomPeerSender | None


async def _recipient_command(
    db: AsyncSession,
    actor: OrgContext,
    assignment: RoomAssignment,
    task: RoomTask,
    source: ExecutionText,
    authz: AuthzService,
) -> UUID | None:
    if assignment.attempt_no == 1 and task.initial_room_agent_id is not None:
        if (
            task.initial_room_agent_id != assignment.room_agent_id
            or assignment.agent_id not in source.agent_ids
            or assignment.supplement_id is not None
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        return None
    previous = None
    if assignment.attempt_no > 1:
        previous = await db.scalar(
            select(RoomAssignment).where(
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
            previous_id=previous.id if previous else None,
            result_id=assignment.id,
        ).with_for_update(read=True)
    )
    if command is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    snapshot = command.snapshot
    version = snapshot.get("effective_input_version", snapshot.get("input_version"))
    message_id = snapshot.get("effective_input_message_id", snapshot.get("input_message_id"))
    legacy_command = (
        not source.product
        and assignment.input_version == 1
        and {
            "input_message_id",
            "input_version",
            "effective_input_message_id",
            "effective_input_version",
        }.isdisjoint(snapshot)
    )
    # i72 commands predate revision pins. Only their fixed synthetic v1 has a safe fallback.
    if (
        assignment.input_version is not None
        and not legacy_command
        and (
            type(version) is not int
            or version != assignment.input_version
            or message_id != str(assignment.input_message_id)
        )
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if (
        assignment.supplement_id is not None
        or command.operation == "followup"
        or snapshot.get("effective_supplement_id") is not None
        or (previous and previous.supplement_id)
    ):
        from app.exceptions import ConflictError
        from app.services.room_terminal_supplements import rotation_supplement

        request = await db.get_one(RoomRequest, task.request_id)
        try:
            authorized = await rotation_supplement(db, command, request, task, previous)
        except ConflictError as exc:
            if exc.code != "ROOM_WORK_STALE":
                raise
            raise GateRejected(GateReason.INVALID_ADMISSION) from None
        if assignment.supplement_id != authorized:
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
) -> tuple[GatePolicy, UUID | None, ExecutionText]:
    """Recheck the frozen input and consent for this target under the room lock."""
    if assignment.input_message_id is not None and assignment.input_message_id != message.id:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if assignment.attempt_no > 1 and assignment.input_version is None:
        from app.services.room_handoffs import handoff_command, handoff_input

        if (command := await handoff_command(db, assignment)) is not None:
            checked = await handoff_input(db, actor, assignment, command, authz)
            return checked.policy, command.id, checked.source
    if task.initial_room_agent_id is None and assignment.input_version is None:
        from app.services.room_peer_child import peer_execution_text

        if (peer := await peer_execution_text(db, actor, task, assignment, authz)) is not None:
            return peer
    source = await read_execution_text(db, message, assignment.input_version)
    command_id = await _recipient_command(db, actor, assignment, task, source, authz)
    policy = await _message_policy(
        db, message, source, actor, source.agent_ids, authz, command_id=command_id
    )
    return policy, command_id, source


async def _supplemented_input(
    db: AsyncSession,
    context: RoomExecutionContext,
    assignment: RoomAssignment,
    task: RoomTask,
    delivery: RoomDelivery,
    source: ExecutionText,
    policy: GatePolicy,
) -> tuple[str, list[dict[str, JsonValue]]]:
    from app.conversation_gate.room_supplements import compose_room_input_text, read_room_supplement
    from app.services.room_followup_input import delivery_supplements

    rows: list[dict[str, JsonValue]] = []
    if assignment.supplement_id is not None:
        request = await db.get_one(RoomRequest, task.request_id)
        row = await read_room_supplement(
            db, request=request, task=task, supplement_id=assignment.supplement_id, policy=policy
        )
        if row.placement != "next_attempt":
            raise GateRejected(GateReason.INVALID_ADMISSION)
        rows.append(
            {
                "supplementId": str(row.id),
                "receiptId": str(row.receipt_id),
                "sequenceNo": row.sequence_no,
                "digest": row.body_digest,
                "text": row.body,
            }
        )
    rows.extend(await delivery_supplements(db, context, delivery, policy=policy))
    if not rows:
        return source.body, []
    parts = [row.get("text") for row in rows]
    if not all(isinstance(part, str) for part in parts):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    combined = compose_room_input_text(
        source.body, [part for part in parts if isinstance(part, str)]
    )
    if delivery.status != "accepted" and await inspect_text(policy, combined) != combined:
        # Each source was independently admitted. A newly formed sensitive value spanning
        # fields cannot be written to the inbox or dispatched under the individual proofs.
        raise GateRejected(GateReason.POLICY_BLOCKED)
    return combined, [{k: v for k, v in row.items() if k != "text"} for row in rows]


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
    policy, command_id, source = await assignment_message_policy(
        db, context, assignment, task, message, room_preflight_authz(db, context)
    )
    from app.services.ag_ui_start_input import start_message_id

    graph_id = (
        start_message_id(context.conversation_id, str(delivery.id), "room-post", protected=True)
        if source.product
        else str(delivery.id)
    )
    text, supplements = (
        await _supplemented_input(db, context, assignment, task, delivery, source, policy)
        if source.product
        else (source.body, [])
    )
    payload: dict[str, JsonValue] = {
        "messages": [{"role": "user", "id": graph_id, "content": text}]
    }
    if supplements:
        from fastapi import HTTPException

        from app.services.conversation_run_queue_payload import validate_queue_input_payload

        try:
            validate_queue_input_payload(payload)
        except HTTPException:
            raise GateRejected(GateReason.LIMIT_EXCEEDED) from None
    digest = ag_ui_request_digest(
        {
            "purpose": "room.assignment.inbox.chat.v1",
            "origin": source.digest,
            **({"supplements": supplements} if supplements else {}),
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
    return _DeliveryValue(delivery, payload, policy, digest, source.sender)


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
        or row.source != (value.sender.source if value.sender else "chat")
        or row.delivery_key != value.delivery.delivery_key
        or row.sender_task_id != (value.sender.task_id if value.sender else context.task_id)
        or row.input_payload != value.payload
        or row.attachment_ids != []
        or row.checkpoint_id is not None
        or row.sender_run_id != (value.sender.run_id if value.sender else None)
        or row.sender_conversation_id != (value.sender.conversation_id if value.sender else None)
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
        source=value.sender.source if value.sender else "chat",
        status="pending",
        priority=0,
        position=(last or 0) + 1,
        revision=1,
        input_payload=value.payload,
        attachment_ids=[],
        sender_task_id=value.sender.task_id if value.sender else context.task_id,
        sender_conversation_id=value.sender.conversation_id if value.sender else None,
        sender_run_id=value.sender.run_id if value.sender else None,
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
