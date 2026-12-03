"""Rehydrate only requester supplements accepted before an assignment left the Room queue."""

from uuid import uuid5

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.models.conversation_run_input import JsonValue
from app.models.room_work_execution import RoomDelivery


async def delivery_supplements(
    db: AsyncSession, context: RoomExecutionContext, delivery: RoomDelivery, *, policy: GatePolicy
) -> list[dict[str, JsonValue]]:
    """Run at inbox creation and again at physical claim under the same assignment authority."""
    from app.conversation_gate.room_supplements import read_queued_room_supplements

    if (
        delivery.id != uuid5(context.assignment_id, "initial")
        or delivery.delivery_key != str(delivery.id)
        or (
            delivery.tenant_id,
            delivery.org_id,
            delivery.room_id,
            delivery.request_id,
            delivery.task_id,
            delivery.assignment_id,
        )
        != (
            context.tenant_id,
            context.org_id,
            context.room_id,
            context.request_id,
            context.task_id,
            context.assignment_id,
        )
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    rows = await read_queued_room_supplements(
        db,
        tenant_id=context.tenant_id,
        org_id=context.org_id,
        room_id=context.room_id,
        assignment_id=context.assignment_id,
        policy=policy,
    )
    result: list[dict[str, JsonValue]] = []
    for row in rows:
        if (
            (
                row.request_id,
                row.task_id,
                row.assignment_id,
                row.requester_user_id,
                row.member_period_id,
            )
            != (
                context.request_id,
                context.task_id,
                context.assignment_id,
                context.user_id,
                context.member_period_id,
            )
            or row.source_run_id is not None
            or row.placement != "queued"
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        result.append(
            {
                "supplementId": str(row.id),
                "sequenceNo": row.sequence_no,
                "receiptId": str(row.receipt_id),
                "digest": row.body_digest,
                "text": row.body,
            }
        )
    return result
