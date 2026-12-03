"""Rotate a real completed attempt and open each assignee's exact history on two APIs."""

import asyncio
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from room_http import checked, revoke
from timeline_client import command, command_input, post
from timeline_read_browser import browser_probe
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture

from app.models.room_work import RoomAssignment


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    room = fx.room_id
    peer = replace(fx, api_base=stack.api_bases[1])
    async with (
        fx.client("requester") as requester,
        peer.client("requester") as alternate,
        fx.client("manager") as manager,
        peer.client("outsider") as outsider,
    ):
        posted = await post(requester, room, "이전 담당 이력 확인", recipient_ids=(fx.agent_a,))
        first = UUID(posted["assignmentIds"][0])
        async with asyncio.timeout(120):
            while True:
                async with fx.db() as db:
                    attempt = await db.get_one(RoomAssignment, first)
                    if attempt.status == "completed":
                        task = str(attempt.task_id)
                        break
                await asyncio.sleep(0.25)
        second, _ = await command(
            requester,
            room,
            command_input(
                room,
                "room_assign",
                uuid4(),
                taskId=task,
                expectedAssignmentId=str(first),
                agentId=str(fx.agent_b),
            ),
        )
        base = f"/api/rooms/{room}/agents/"
        old = base + str(fx.agent_a) + "/assignments"
        new = base + str(fx.agent_b) + "/assignments"

        async def items(client, path, current):
            page = await checked(client, "GET", path, 200, params={"current": str(current).lower()})
            return page.json()["items"]

        async with asyncio.timeout(30):
            while True:
                previous = await items(alternate, old, False)
                following = await items(requester, new, True)
                if previous and following:
                    break
                await asyncio.sleep(0.2)
        a, b = previous[0], following[0]
        old_id, new_id = a["assignment"]["id"], b["assignment"]["id"]
        if not (
            old_id == str(first)
            and old_id != new_id
            and len(previous) == len(following) == 1
            and a["assignment"]["taskId"] == b["assignment"]["taskId"] == task
            and a["assignment"]["attemptNo"] == 1
            and b["assignment"]["attemptNo"] == 2
            and not a["current"]
            and b["current"]
            and a["assignment"]["detailAllowed"]
        ):
            raise AssertionError(("History mixed distinct attempts", second.get("workStatus")))
        if await items(requester, old, True) or await items(requester, new, False):
            raise AssertionError("An attempt was attributed to another assignee")
        public = await items(manager, old, False)
        if len(public) != 1 or public[0]["assignment"]["detailAllowed"]:
            raise AssertionError("Room manager gained private work detail")
        await checked(outsider, "GET", old, 404, params={"current": "false"})
        ui = await browser_probe(
            fx, stack, folder, "agent_history_browser", [str(fx.agent_a), old_id, new_id]
        )
        await revoke(manager, fx.room_grant_id)
        await checked(alternate, "GET", old, 404, params={"current": "false"})
    return {
        "replicas": 2,
        "old_attempts": 1,
        "new_attempts": 1,
        "cross_agent_attempts": 0,
        "manager_private_detail": False,
        "revoked_status": 404,
        "browser": ui,
    }
