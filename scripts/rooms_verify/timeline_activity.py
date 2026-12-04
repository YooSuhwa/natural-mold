"""Place a requester decision outside the eight recent rooms and reconcile its badge and slot."""

import asyncio
from pathlib import Path
from uuid import UUID, uuid4

from room_http import checked
from timeline_client import command, command_input, post
from timeline_read_browser import browser_probe
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture

from app.models.room_work import RoomAssignment


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    async with fx.client("requester") as requester, fx.client("manager") as manager:
        root = await post(requester, fx.room_id, "담당 변경 검토", recipient_ids=(fx.agent_a,))
        attempt = root["assignmentIds"][0]
        async with asyncio.timeout(120):
            while True:
                async with fx.db() as db:
                    a = await db.get_one(RoomAssignment, UUID(attempt))
                    if a.status == "completed":
                        task = str(a.task_id)
                        break
                await asyncio.sleep(0.25)
        await command(
            manager,
            fx.room_id,
            command_input(
                fx.room_id,
                "room_assign",
                uuid4(),
                taskId=task,
                expectedAssignmentId=attempt,
                agentId=str(fx.agent_b),
            ),
        )
        await command(
            manager,
            fx.room_id,
            command_input(
                fx.room_id,
                "room_post",
                uuid4(),
                text="새 멘션",
                recipientIds=[{"kind": "user", "id": str(fx.requester_id)}],
            ),
        )
        for _ in range(9):
            await checked(requester, "POST", "/api/rooms", 201, json={"request_id": str(uuid4())})
        data = (
            await checked(
                requester, "GET", "/api/rooms", 200, params={"limit": 8, "attention": "true"}
            )
        ).json()
        if len(data["items"]) != 8 or any(row["id"] == str(fx.room_id) for row in data["items"]):
            raise AssertionError("Decision fixture did not fall outside the recent eight")
        attention = data["attention"]
        if len(attention) != 1 or attention[0]["id"] != str(fx.room_id):
            raise AssertionError("Pending room missing or duplicated after eight recent rooms")
        state = attention[0]["activity"]
        if (
            not state["unread"]
            or state["decisions"] != 1
            or state["badge_count"] < 1
            or state["running"]
        ):
            raise AssertionError(("Incorrect current room indicator", state))
        ui = await browser_probe(fx, stack, folder, "activity_browser", [str(fx.room_id)])
    return {
        "rooms": 10,
        "recent": 8,
        "extra_decisions": 1,
        "badge_count": state["badge_count"],
        "browser": ui,
    }
