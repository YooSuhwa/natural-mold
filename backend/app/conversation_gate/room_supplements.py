"""Authenticate a separately admitted follow-up before it can enter a Room model input."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, cast
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_gate.admission_versions import recheck_policy_dependencies
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.conversation_gate.room_text import (
    FollowupPlacement,
    RoomTextScope,
    verify_room_text_digest,
)
from app.models.room_journal import RoomCommandReceipt
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest, RoomTask
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES

if TYPE_CHECKING:
    from app.authz.room_execution_context import RoomExecutionContext
    from app.models.room_supplement import RoomSupplement


def compose_room_input_text(root: str, parts: Sequence[str]) -> str:
    """Compose one ordinary user message for LangGraph and its recovery checkpoint."""
    text = "\n\n".join((root, *parts))
    if len(text.encode("utf-8")) > MAX_QUEUE_INPUT_BYTES:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    return text


def verify_room_supplement(
    row: RoomSupplement,
    receipt: RoomCommandReceipt,
    source_assignment: RoomAssignment,
    request: RoomRequest,
    message: RoomMessage,
) -> None:
    from app.services.room_followup_steer import steer_target_digest

    scope_ids = (request.tenant_id, request.org_id, request.room_id)
    if (
        any(
            (item.tenant_id, item.org_id, item.room_id) != scope_ids
            for item in (row, receipt, source_assignment, message)
        )
        or (row.receipt_id, row.assignment_id, row.request_id, row.task_id)
        != (receipt.id, source_assignment.id, request.id, source_assignment.task_id)
        or request.id != source_assignment.request_id
        or request.message_id != message.id
        or row.requester_user_id != request.requester_user_id
        or row.member_period_id != request.member_period_id
        or (receipt.actor_user_id, receipt.member_period_id, receipt.operation)
        != (row.requester_user_id, row.member_period_id, "room_followup")
        or message.author_user_id != request.requester_user_id
        or message.member_period_id != request.member_period_id
        or row.placement not in {"next_attempt", "queued", "running", "held"}
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    scope = RoomTextScope(
        tenant_id=row.tenant_id,
        org_id=row.org_id,
        room_id=row.room_id,
        actor_user_id=row.requester_user_id,
        member_period_id=row.member_period_id,
        command_id=receipt.command_id,
        command_digest=receipt.request_digest,
        operation="followup",
        target_id=row.id,
        target_version=1,
        audience="requester",
        thread_id=message.thread_id,
        target_agent_ids=(source_assignment.agent_id,),
        request_id=request.id,
        task_id=source_assignment.task_id,
        assignment_id=source_assignment.id,
        attempt_no=source_assignment.attempt_no,
        followup_placement=cast(FollowupPlacement, row.placement),
        followup_sequence=row.sequence_no,
        followup_target_digest=steer_target_digest(row),
    )
    verify_room_text_digest(
        scope,
        text=row.body,
        policy_version=row.policy_version,
        semantic_digest=row.policy_semantic_digest,
        detector=row.detector_version,
        digest=row.body_digest,
    )


def _sources() -> Select[
    tuple[RoomSupplement, RoomCommandReceipt, RoomAssignment, RoomRequest, RoomMessage]
]:
    from app.models.room_supplement import RoomSupplement

    return (
        select(RoomSupplement, RoomCommandReceipt, RoomAssignment, RoomRequest, RoomMessage)
        .select_from(RoomSupplement)
        .outerjoin(RoomCommandReceipt, RoomCommandReceipt.id == RoomSupplement.receipt_id)
        .outerjoin(RoomAssignment, RoomAssignment.id == RoomSupplement.assignment_id)
        .outerjoin(RoomRequest, RoomRequest.id == RoomAssignment.request_id)
        .outerjoin(RoomMessage, RoomMessage.id == RoomRequest.message_id)
        .execution_options(populate_existing=True)
    )


def _verify_source(
    row: RoomSupplement,
    receipt: RoomCommandReceipt | None,
    source: RoomAssignment | None,
    request: RoomRequest | None,
    message: RoomMessage | None,
    policy: GatePolicy,
    semantics: str,
) -> RoomSupplement:
    if receipt is None or source is None or request is None or message is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    verify_room_supplement(row, receipt, source, request, message)
    if (
        policy.surface != "room_text"
        or policy.tenant_id != request.tenant_id
        or policy.detector_version != row.detector_version
        or semantics != row.policy_semantic_digest
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    return row


async def read_room_supplement(
    db: AsyncSession,
    *,
    request: RoomRequest,
    task: RoomTask,
    supplement_id: UUID,
    policy: GatePolicy | None = None,
) -> RoomSupplement:
    from app.conversation_gate.room_delivery import room_policy_semantic_digest
    from app.models.room_supplement import RoomSupplement

    if (request.tenant_id, request.org_id, request.room_id, request.id) != (
        task.tenant_id,
        task.org_id,
        task.room_id,
        task.request_id,
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    query = _sources().where(
        RoomSupplement.id == supplement_id,
        RoomSupplement.request_id == request.id,
        RoomSupplement.task_id == task.id,
        RoomSupplement.room_id == task.room_id,
        RoomSupplement.tenant_id == task.tenant_id,
        RoomSupplement.org_id == task.org_id,
    )
    result = (await db.execute(query)).tuples().one_or_none()
    if result is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    row, receipt, source, _, message = result
    protection = policy or await read_room_publication_policy(db, request.tenant_id)
    _verify_source(
        row, receipt, source, request, message, protection, room_policy_semantic_digest(protection)
    )
    if policy is None:
        await recheck_policy_dependencies(db, protection)
    return row


async def read_queued_room_supplements(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    org_id: UUID,
    room_id: UUID,
    assignment_id: UUID,
    policy: GatePolicy,
) -> list[RoomSupplement]:
    from app.conversation_gate.room_delivery import room_policy_semantic_digest
    from app.models.room_supplement import RoomSupplement

    query = (
        _sources()
        .where(
            RoomSupplement.tenant_id == tenant_id,
            RoomSupplement.org_id == org_id,
            RoomSupplement.room_id == room_id,
            RoomSupplement.assignment_id == assignment_id,
            RoomSupplement.placement == "queued",
        )
        .order_by(RoomSupplement.sequence_no, RoomSupplement.id)
    )
    sources = (await db.execute(query)).tuples().all()
    if not sources:
        return []
    semantics = room_policy_semantic_digest(policy)
    return [
        _verify_source(row, receipt, source, request, message, policy, semantics)
        for row, receipt, source, request, message in sources
    ]


async def read_answered_room_supplements(
    db: AsyncSession, room: RoomExecutionContext
) -> list[RoomSupplement]:
    """What the requester added to this Room chat while its runs worked and a model answered.

    One that the current policy no longer admits is left out, as is one without its admission.
    """
    from app.conversation_gate.room_delivery import room_policy_semantic_digest
    from app.models.room_supplement import RoomSupplement

    query = (
        _sources()
        .where(
            RoomSupplement.tenant_id == room.tenant_id,
            RoomSupplement.org_id == room.org_id,
            RoomSupplement.room_id == room.room_id,
            RoomSupplement.request_id == room.request_id,
            RoomSupplement.task_id == room.task_id,
            RoomSupplement.requester_user_id == room.user_id,
            RoomSupplement.member_period_id == room.member_period_id,
            RoomSupplement.confirmed_reply_digest.is_not(None),
            RoomAssignment.binding_id == room.binding_id,
        )
        .order_by(RoomAssignment.attempt_no, RoomSupplement.sequence_no)
    )
    sources = (await db.execute(query)).tuples().all()
    if not sources:
        return []
    admitted = []
    try:
        policy = await read_room_publication_policy(db, room.tenant_id)
    except GateRejected:
        return []
    semantics = room_policy_semantic_digest(policy)
    for row, receipt, source, request, message in sources:
        try:
            admitted.append(
                _verify_source(row, receipt, source, request, message, policy, semantics)
            )
        except GateRejected:
            continue
    return admitted
