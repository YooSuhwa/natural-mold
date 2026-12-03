"""Room approval metadata and its badge are private to the requester's original membership."""

from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.notification_queries import (
    list_notifications,
    mark_all_read,
    mark_read,
    unread_count,
)
from app.authz.notifications import Target, notify
from app.authz.room_approval_notifications import ROOM_APPROVAL_TARGET
from app.authz.runtime import runtime_authz
from app.exceptions import AppError
from app.models.notification import Notification
from tests.authz.d04_support import OTHER_USER_ID
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.room_execution_fixture import seed_unit_room_execution


@pytest.mark.parametrize("kind", ["approval.requested", "approval.expiring", "approval.decided"])
async def test_room_bell_checks_recipient_and_never_discloses_physical_work(
    db: AsyncSession, kind: str
) -> None:
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    approval, ctx = rows.approval, rows.actor
    assert approval is not None
    if kind == "approval.decided":
        approval.status = "expired"
        await db.flush()

    async def deliver() -> list[Notification]:
        return await notify(
            db,
            kind=kind,
            org_id=ctx.org_id,
            tenant_id=ctx.tenant_id,
            recipients=[OTHER_USER_ID, ctx.user_id],
            target=Target("approval_request", approval.id, "private preview"),
            payload={"source": "chat", "preview": "private preview", "run": str(rows.run.id)},
            link=f"/conversations/{rows.conversation.id}",
        )

    [stored] = await deliver()
    await db.commit()
    link = f"/projects/{rows.room.id}?assignment={rows.assignment.id}"
    assert (stored.user_id, stored.target_type, stored.target_id) == (
        ctx.user_id,
        ROOM_APPROVAL_TARGET,
        approval.id,
    )
    assert stored.payload == {"source": "room"} and stored.link == link
    # The read path derives the destination anew, even for damaged or stale materialized text.
    stored.link = f"/conversations/{rows.conversation.id}"
    stored.payload = {"target_name": "private preview", "run": str(rows.run.id)}
    stored.actor_id = OTHER_USER_ID
    await db.commit()
    page = await list_notifications(db, runtime_authz(), ctx, cursor=None, limit=1, unread=True)
    [bell] = page.items
    assert bell.target and bell.target.id == approval.id and bell.target.name is None
    assert bell.actor is None and bell.payload == {"source": "room"} and bell.link == link
    for hidden in ("private preview", str(rows.run.id), str(rows.conversation.id)):
        assert hidden not in page.model_dump_json()
    counts = await unread_count(db, ctx)
    assert counts.total == 1 and counts.by_org == {str(ctx.org_id): 1}

    rows.period.ended_at = datetime.now(UTC)
    await db.commit()
    assert await deliver() == []
    hidden_page = await list_notifications(
        db, runtime_authz(), ctx, cursor=None, limit=1, unread=True
    )
    assert hidden_page.items == [] and not hidden_page.has_more and hidden_page.next_cursor is None
    counts = await unread_count(db, ctx)
    assert counts.total == 0 and counts.by_org == {}
    assert await mark_all_read(db, ctx) == 0
    with pytest.raises(AppError) as missing:
        await mark_read(db, ctx, stored.id)
    assert missing.value.status == 404

    [rejoined] = await seed_confirmed_membership(db, ctx.user_id, rows.room)
    assert rejoined.id != rows.period.id
    await db.commit()
    assert await deliver() == []
    assert (await unread_count(db, ctx)).total == 0
    await db.delete(approval)
    await db.commit()
    page = await list_notifications(db, runtime_authz(), ctx, cursor=None, limit=1, unread=False)
    assert page.items == []
