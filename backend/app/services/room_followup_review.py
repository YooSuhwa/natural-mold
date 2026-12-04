"""Settle undelivered Room instructions and publish their requester-only review notices."""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import Select, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.models.room_journal import RoomEvent
from app.models.room_supplement import RoomSupplement
from app.services.room_journal import append_event


async def mark_followup_review(
    db: AsyncSession,
    *,
    assignment_id: UUID,
    source_run_id: UUID,
    placement: Literal["running", "held"],
) -> None:
    # Run and wait finalizers own a physical lock. A separate Room transaction
    # projects this durable fact, preserving the normal Room -> run lock order.
    item = RoomSupplement
    await db.execute(
        update(item)
        .where(
            item.assignment_id == assignment_id,
            item.placement == placement,
            item.source_run_id == source_run_id,
            item.dispatched_at.is_(None),
            item.review_required_at.is_(None),
            item.delivery_run_id.is_(None),
        )
        .values(review_required_at=datetime.now(UTC))
    )


def pending_reviews() -> Select[tuple[UUID, UUID, UUID]]:
    item, event = RoomSupplement, RoomEvent
    emitted = select(event.id).where(
        event.room_id == item.room_id,
        event.origin_kind == "supplement",
        event.origin_id == item.id,
        event.kind == "supplement.review_required",
    )
    return select(item.room_id, item.tenant_id, item.org_id).where(
        item.review_required_at.is_not(None), ~emitted.exists()
    )


async def project_followup_reviews(
    db: AsyncSession, actor: OrgContext, room_id: UUID, *, limit: int
) -> int:
    item = RoomSupplement
    query = (
        pending_reviews()
        .with_only_columns(
            item.id,
            item.request_id,
            item.assignment_id,
            item.requester_user_id,
            item.policy_version,
        )
        .where(
            item.room_id == room_id, item.tenant_id == actor.tenant_id, item.org_id == actor.org_id
        )
    )
    rows = (await db.execute(query.order_by(item.review_required_at, item.id).limit(limit))).all()
    for row in rows:
        await append_event(
            db,
            actor,
            room_id=room_id,
            origin_kind="supplement",
            origin_id=row.id,
            ordinal=1,
            frame=0,
            object_version=1,
            kind="supplement.review_required",
            audience="requester",
            recipient_user_id=row.requester_user_id,
            request_id=row.request_id,
            assignment_id=row.assignment_id,
            status="needs_review",
            policy_version=row.policy_version,
        )
    return len(rows)
