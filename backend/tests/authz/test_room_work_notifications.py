"""A hidden Room run cannot produce an entry in the requester's personal bell."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chat_notification_outbox import ChatNotificationOutbox
from app.models.conversation import ROOM_SOURCE
from app.models.notification import Notification
from app.services.chat_notification_outbox import drain_chat_notification_outbox
from tests.authz.chat_notification_result_fixture import GoalResult, goal_result
from tests.authz.h02_support import PATH, push
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID

__all__ = ["goal_result"]


@pytest.mark.parametrize("already_queued", [False, True])
async def test_room_goal_does_not_emit_a_personal_notice(
    db: AsyncSession, goal_result: GoalResult, already_queued: bool
) -> None:
    if already_queued:
        await goal_result.enqueue(db)
    goal_result.conversation.source = ROOM_SOURCE
    await db.commit()
    await goal_result.enqueue(db)
    await db.commit()
    assert await drain_chat_notification_outbox(db, tenant_id=TEST_TENANT_ID) == int(already_queued)
    await db.commit()
    assert await db.scalar(select(Notification.id)) is None
    receipts = list(await db.scalars(select(ChatNotificationOutbox.status)))
    assert receipts == (["suppressed"] if already_queued else [])


async def test_room_work_receipt_is_absent_from_personal_bell_and_direct_routes(
    db: AsyncSession, client: AsyncClient, goal_result: GoalResult
) -> None:
    notice = await goal_result.deliver(db)
    path = f"{PATH}/{notice.id}"
    assert (await client.get(f"{path}/destination")).status_code == 200
    goal_result.conversation.source = ROOM_SOURCE
    await db.commit()
    ordinary = await push(db, kind="trigger.blocked")

    page = (await client.get(PATH, params={"unread": True, "limit": 1})).json()
    assert [item["id"] for item in page["items"]] == [str(ordinary.id)]
    assert not page["has_more"] and page["next_cursor"] is None
    assert (await client.get(f"{PATH}/unread-count")).json() == {
        "total": 1,
        "by_org": {str(TEST_ORG_ID): 1},
    }
    assert (await client.get(f"{path}/destination")).status_code == 404
    assert (await client.get(f"{path}/result")).status_code == 404
    assert (await client.post(f"{path}/read")).status_code == 404
    assert (await client.delete(path)).status_code == 404
    assert (await client.post(f"{PATH}/read-all")).json() == {"updated": 1}
    await db.refresh(notice)
    assert notice.read_at is None

    # A bell can outlive the outbox row when its conversation is purged.
    # Without the receipt the personal API cannot establish the work's origin.
    receipt = (await db.scalars(select(ChatNotificationOutbox))).one()
    await db.delete(receipt)
    await db.commit()
    assert (await client.get(PATH, params={"unread": True})).json()["items"] == []
    assert (await client.get(f"{PATH}/unread-count")).json() == {"total": 0, "by_org": {}}
