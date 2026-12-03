"""Open a requester-only decision from the actual Room, reject it and recheck its receipt."""

from pathlib import Path
from uuid import UUID, uuid4

from room_http import checked
from timeline_client import command, command_input, post
from timeline_read_browser import browser_probe
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture

from app.models.room_work import RoomAssignment


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    await stack.worker.stop()
    room = fx.room_id
    async with fx.client("requester") as requester, fx.client("manager") as manager:
        posted = await post(requester, room, "공유 초안 업무 검토", recipient_ids=(fx.agent_a,))
        attempt = posted["assignmentIds"][0]
        async with fx.db() as db:
            row = await db.get_one(RoomAssignment, UUID(attempt))
            task = str(row.task_id)
        proposal, _ = await command(
            manager,
            room,
            command_input(
                room,
                "room_assign",
                uuid4(),
                expectedAssignmentId=attempt,
                taskId=task,
                agentId=str(fx.agent_b),
            ),
        )
        receipt = await browser_probe(
            fx,
            stack,
            folder,
            "work_browser",
            [
                proposal["proposalId"],
                posted["messageId"],
                attempt,
            ],
        )
        page = (
            await checked(
                requester,
                "GET",
                f"/api/rooms/{room}/work-items",
                200,
                params={"group": "decisions"},
            )
        ).json()
        if page["total"] != 0 or page["items"]:
            raise AssertionError("The rejected decision persisted in the authorized work list")
    return {**receipt, "remaining_decisions": 0}
