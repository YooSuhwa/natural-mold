"""The personal retention sweep preserves a retained Room's interrupted work."""

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.room_work_execution import RoomExecutionBinding
from app.services.retention import targets
from app.services.retention.conversations import delete_conversation_row
from tests.authz.e01_support import OTHER_USER_ID, add_agent
from tests.authz.e02_support import seed_admin
from tests.authz.e08_support import (
    NOW,
    RETENTION,
    add_conversation,
    days_ago,
    exists,
    mark_removed,
    sweep,
)
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.rooms.room_execution_fixture import seed_room_execution


@pytest.mark.parametrize("state", ["open", "archived", "soft_deleted"])
async def test_preview_and_sweep_preserve_bound_work(
    db: AsyncSession, client: AsyncClient, state: str
) -> None:
    await seed_admin(db)
    agent = await add_agent(db)
    rows = await seed_room_execution(
        db, actor=unit_context(OTHER_USER_ID), agent=agent, waiting_approval=True
    )
    old = days_ago(60)
    rows.conversation.last_activity_at = old
    rows.conversation.updated_at = rows.run.created_at = rows.run.updated_at = old.replace(
        tzinfo=None
    )
    # The requester transferred ownership before leaving the organization.
    rows.room.user_id = TEST_USER_ID
    if state == "archived":
        rows.room.archived_at = old
    if state == "soft_deleted":
        rows.room.deleted_at = old
    assert rows.run.is_active is False
    await mark_removed(db, OTHER_USER_ID, old)

    departed = await add_conversation(db, agent, user=OTHER_USER_ID, last_activity=NOW)
    orphan = Conversation(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        agent_id=agent.id,
        agent_name_snapshot=agent.name,
        source=ROOM_SOURCE,
        last_activity_at=old,
        updated_at=old.replace(tzinfo=None),
    )
    db.add(orphan)
    await db.commit()
    body = {"conversation_days": 30, "removed_member_days": 30, "agent_trash_days": 30}
    headers = {"If-Match": (await client.get(RETENTION)).headers["etag"]}
    preview = await client.put(RETENTION, json=body, headers=headers)
    assert preview.status_code == 200, preview.text
    assert preview.json()["saved"] is False
    assert preview.json()["preview"]["conversations"] == 1
    assert preview.json()["preview"]["removed_member_conversations"] == 1

    # Even if a candidate list included the thread, the locked delete rechecks its binding.
    org = targets.OrgIds(TEST_ORG_ID, TEST_TENANT_ID)
    for candidates in (
        targets.expired_conversations(org, 30, NOW),
        targets.member_conversations(org, targets.expired_members(org, 30, NOW)),
    ):
        assert await delete_conversation_row(db, rows.conversation.id, candidates) is None
    await db.commit()
    confirmed = await client.put(RETENTION, json={**body, "confirm": True}, headers=headers)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["saved"] is True
    counts = (await sweep())[TEST_ORG_ID]
    assert (counts.conversations, counts.removed_member_conversations) == (1, 1)
    assert await exists(Conversation, rows.conversation.id)
    assert await exists(RoomExecutionBinding, rows.binding.id)
    assert not await exists(Conversation, departed)
    assert not await exists(Conversation, orphan.id)
