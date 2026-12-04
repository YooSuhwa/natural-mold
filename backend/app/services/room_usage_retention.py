"""Keep request-level spend when account erasure cascades private room conversations."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation_run import ConversationRun
from app.models.image_description_charge import ImageDescriptionCharge
from app.models.room import Room
from app.models.room_work import RoomRequest
from app.models.room_work_execution import RoomExecutionBinding
from app.services.room_usage import room_spend


async def lock_erased_room_budgets(db: AsyncSession, user_id: UUID) -> None:
    """Lock parents in dispatch order before account cleanup takes conversation locks."""
    bindings = select(RoomExecutionBinding).where(RoomExecutionBinding.requester_user_id == user_id)
    for model, key in (
        (Room, RoomExecutionBinding.room_id),
        (RoomRequest, RoomExecutionBinding.request_id),
    ):
        await db.execute(
            select(model.id)
            .where(model.id.in_(bindings.with_only_columns(key)))
            .order_by(model.id)
            .with_for_update(key_share=True)
        )


async def lock_erased_room_runs(db: AsyncSession, user_id: UUID) -> None:
    """After locking conversations, freeze the accounting rows their deletion cascades.

    Terminal writes reference the physical run. Supplemental settlements claim the charge
    first, so a writer already in flight must be allowed to finish and erasure retried.
    """
    bindings = select(RoomExecutionBinding).where(RoomExecutionBinding.requester_user_id == user_id)
    runs = select(ConversationRun.id).where(
        ConversationRun.conversation_id.in_(
            bindings.with_only_columns(RoomExecutionBinding.conversation_id)
        )
    )
    try:
        async with db.begin_nested():
            await db.execute(runs.order_by(ConversationRun.id).with_for_update(nowait=True))
            await db.execute(
                select(ImageDescriptionCharge.id)
                .where(ImageDescriptionCharge.run_id.in_(runs))
                .order_by(ImageDescriptionCharge.id)
                .with_for_update(nowait=True)
            )
    except DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) != "55P03":
            raise
        from app.services.user_service import ActiveConversationRunConflict

        raise ActiveConversationRunConflict("room usage settlement in progress") from error


async def retain_erased_room_usage(db: AsyncSession, user_id: UUID) -> None:
    """Roll up only the locked histories immediately before the User deletion."""
    conversations = await db.execute(
        select(RoomRequest, RoomExecutionBinding.conversation_id)
        .join(RoomExecutionBinding, RoomExecutionBinding.request_id == RoomRequest.id)
        .where(RoomExecutionBinding.requester_user_id == user_id)
        .order_by(RoomRequest.id, RoomExecutionBinding.conversation_id)
    )
    for request, conversation_id in conversations:
        spend = await room_spend(
            db, room_id=request.room_id, request_id=request.id, conversation_id=conversation_id
        )
        request.retained_priced_usd += spend.priced_usd
        request.retained_tokens += spend.total_tokens
        request.retained_unpriced_count += spend.unpriced_count
        request.retained_pending_count += spend.pending_count
