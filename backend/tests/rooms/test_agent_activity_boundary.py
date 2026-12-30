"""Hidden assignment activity must not change a requester's personal agent navigation."""

from datetime import datetime, timedelta

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import Agent
from app.models.conversation import Conversation
from tests.authz.unit_scope_fixture import unit_context
from tests.integration._seed import seed_conversation_with_agent
from tests.rooms.room_execution_fixture import seed_room_execution
from tests.test_ag_ui_v1_read_recovery import _sign_in


async def test_bound_room_work_does_not_change_personal_agent_activity(
    raw_client: AsyncClient, db: AsyncSession
) -> None:
    await _sign_in(raw_client)
    older = await db.get(Conversation, await seed_conversation_with_agent(agent_name="Earlier"))
    newer = await db.get(Conversation, await seed_conversation_with_agent(agent_name="Later"))
    assert older is not None and newer is not None and older.agent_id and newer.agent_id
    earlier = datetime(2026, 1, 2)
    later = earlier + timedelta(hours=1)
    older.last_activity_at, older.unread_count = earlier, 2
    newer.last_activity_at, newer.unread_count = later, 3
    await db.commit()

    agent = await db.get(Agent, older.agent_id)
    assert agent is not None
    work = await seed_room_execution(db, actor=unit_context(older.user_id), agent=agent)
    work.conversation.last_activity_at = later + timedelta(hours=1)
    work.conversation.unread_count = 9
    await db.commit()

    for path in ("/api/agents", "/api/agents/summary"):
        response = await raw_client.get(path)
        assert response.status_code == 200, response.text
        assert [
            (row["id"], row["last_used_at"], row["unread_count"]) for row in response.json()
        ] == [
            (str(newer.agent_id), later.isoformat(), 3),
            (str(older.agent_id), earlier.isoformat(), 2),
        ]
    detail = await raw_client.get(f"/api/agents/{older.agent_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["unread_count"] == 2
