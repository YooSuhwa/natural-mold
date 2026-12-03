"""Accept additional requester text only while the target is still in the Room queue."""

from uuid import uuid5

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery


async def queued_followup_available(db: AsyncSession, assignment: RoomAssignment) -> bool:
    """The command and the native dispatcher serialize on the same Room lock at commit."""
    attempt = RoomAssignment
    delivery = RoomDelivery
    delivery_id = uuid5(assignment.id, "initial")
    pending = (
        select(delivery.id)
        .join(attempt, attempt.id == delivery.assignment_id)
        .where(
            attempt.id == assignment.id,
            attempt.tenant_id == assignment.tenant_id,
            attempt.org_id == assignment.org_id,
            attempt.room_id == assignment.room_id,
            attempt.request_id == assignment.request_id,
            attempt.task_id == assignment.task_id,
            attempt.is_current.is_(True),
            attempt.status == "queued",
            attempt.wait_reason == "turn",
            attempt.hold_reason.is_(None),
            attempt.binding_id.is_(None),
            delivery.id == delivery_id,
            delivery.delivery_key == str(delivery_id),
            delivery.tenant_id == attempt.tenant_id,
            delivery.org_id == attempt.org_id,
            delivery.room_id == attempt.room_id,
            delivery.request_id == attempt.request_id,
            delivery.task_id == attempt.task_id,
            delivery.status == "pending",
            delivery.binding_id.is_(None),
            delivery.conversation_id.is_(None),
            delivery.input_id.is_(None),
            delivery.input_digest.is_(None),
            ~select(RoomAssignmentRun.id)
            .where(RoomAssignmentRun.assignment_id == attempt.id)
            .exists(),
        )
    )
    return bool(await db.scalar(select(pending.exists())))


async def next_followup_sequence(db: AsyncSession, assignment: RoomAssignment) -> int:
    from app.models.room_supplement import RoomSupplement

    latest = await db.scalar(
        select(func.max(RoomSupplement.sequence_no)).where(
            RoomSupplement.assignment_id == assignment.id,
            RoomSupplement.room_id == assignment.room_id,
            RoomSupplement.org_id == assignment.org_id,
            RoomSupplement.tenant_id == assignment.tenant_id,
        )
    )
    return (latest or 0) + 1


async def check_queued_followup_size(
    db: AsyncSession, assignment: RoomAssignment, text: str
) -> None:
    """Apply the native queue's serialized payload limit to the proposed complete input."""
    from app.conversation_gate.decisions import GateReason, GateRejected
    from app.conversation_gate.room_supplements import compose_room_input_text
    from app.models.room_journal import RoomMessageVersion
    from app.models.room_supplement import RoomSupplement
    from app.services.conversation_run_queue_payload import validate_queue_input_payload

    root = await db.scalar(
        select(RoomMessageVersion.body).where(
            RoomMessageVersion.room_id == assignment.room_id,
            RoomMessageVersion.message_id == assignment.input_message_id,
            RoomMessageVersion.version == assignment.input_version,
            RoomMessageVersion.tenant_id == assignment.tenant_id,
            RoomMessageVersion.org_id == assignment.org_id,
            RoomMessageVersion.state.in_(("posted", "edited")),
        )
    )
    if root is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    parts = []
    if assignment.supplement_id is not None:
        inherited = await db.scalar(
            select(RoomSupplement.body).where(
                RoomSupplement.id == assignment.supplement_id,
                RoomSupplement.room_id == assignment.room_id,
                RoomSupplement.request_id == assignment.request_id,
                RoomSupplement.task_id == assignment.task_id,
                RoomSupplement.placement == "next_attempt",
            )
        )
        if inherited is None:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        parts.append(inherited)
    parts.extend(
        await db.scalars(
            select(RoomSupplement.body)
            .where(
                RoomSupplement.assignment_id == assignment.id,
                RoomSupplement.room_id == assignment.room_id,
                RoomSupplement.placement == "queued",
            )
            .order_by(RoomSupplement.sequence_no)
        )
    )
    parts.append(text)
    combined = compose_room_input_text(root, parts)
    # Protected ordinary Room graph IDs are canonical, hyphenated UUIDs at dispatch.
    validate_queue_input_payload(
        {"messages": [{"role": "user", "id": str(assignment.id), "content": combined}]}
    )
