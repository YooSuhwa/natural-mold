"""An accepted synthesis is already assigned before its first step is dispatched."""

from uuid import UUID, uuid4

from httpx import AsyncClient

from app.models.room_work import RoomRequest
from app.services.office_roster import _pending_requests
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.test_room_retry_versions import _send, scene

__all__ = ["scene"]


async def test_show_only_requests_that_can_be_assigned(
    client: AsyncClient, scene: DirectWork
) -> None:
    saved = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text="Draft an invitation and summarize it.",
        recipientIds=[{"kind": "agent", "id": str(agent.id)} for agent in scene.agents],
        aggregateAgentId=str(scene.agents[-1].id),
    )
    assert "requestId" in saved, saved
    async with TestSession() as db:
        request = await db.get_one(RoomRequest, UUID(str(saved["requestId"])))
        assert request.plan_state == "running"
        current = {scene.actor.user_id: scene.period.id}
        assert not await _pending_requests(db, scene.actor, scene.room.id, current)
        request.plan_state = "stopped"
        await db.flush()
        [pending] = await _pending_requests(db, scene.actor, scene.room.id, current)
        assert pending.message_id == request.message_id
        assert not await _pending_requests(db, scene.actor, scene.room.id, {})
        request.plan_state = None
        await db.flush()
        assert await _pending_requests(db, scene.actor, scene.room.id, current) == [pending]
