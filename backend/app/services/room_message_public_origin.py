"""Check the original publication of a withdrawn Room slot without loading its former text."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.room_journal import RoomCommandReceipt, RoomEvent, RoomMessageVersion
from app.models.room_work import RoomMessage


async def has_public_message_origin(db: AsyncSession, message: RoomMessage) -> bool:
    try:
        command_id = UUID(message.client_request_id)
    except (AttributeError, TypeError, ValueError):
        return False
    revision, receipt, event = RoomMessageVersion, RoomCommandReceipt, RoomEvent
    result = await db.scalar(
        select(receipt.result)
        .select_from(revision)
        .join(receipt, receipt.id == revision.receipt_id)
        .join(
            event,
            (event.origin_id == receipt.id)
            & (event.message_id == revision.message_id)
            & (event.message_version == revision.version),
        )
        .where(
            *(model.room_id == message.room_id for model in (revision, receipt, event)),
            *(model.org_id == message.org_id for model in (revision, receipt, event)),
            *(model.tenant_id == message.tenant_id for model in (revision, receipt, event)),
            revision.message_id == message.id,
            revision.version == 1,
            revision.state == "posted",
            func.length(revision.body_digest) == 64,
            func.length(revision.policy_semantic_digest) == 64,
            func.length(revision.detector_version) > 0,
            event.policy_version == revision.policy_version,
            event.object_version == 1,
            event.kind == "message.posted",
            event.origin_kind == "command",
            event.audience == "room",
            event.recipient_user_id.is_(None),
            event.assignment_id.is_(None),
            event.ordinal == 0,
            event.frame == 0,
            receipt.operation == "room_post",
            receipt.command_id == command_id,
            receipt.actor_user_id == message.author_user_id,
            receipt.member_period_id == message.member_period_id,
            receipt.member_period_id.is_not(None),
            receipt.digest_version.startswith("tenant-hmac-v1:"),
            func.length(receipt.request_digest) == 64,
        )
    )
    return (
        isinstance(result, dict)
        and result.get("messageId") == str(message.id)
        and result.get("threadId") == str(message.thread_id)
        and type(result.get("messageVersion")) is int
        and result["messageVersion"] == 1
    )
