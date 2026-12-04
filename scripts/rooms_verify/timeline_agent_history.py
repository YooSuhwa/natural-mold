"""Rotate a real completed attempt and open each assignee's exact history on two APIs."""

import asyncio
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

from file_s17_policy import base
from room_http import checked, revoke
from timeline_client import command, command_input
from timeline_read_browser import browser_probe
from timeline_stack import TimelineStack
from work_file_s17 import completed_candidate, file_worker
from work_fixtures import WorkFixture

from app.models.room_work import RoomAssignment


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    room = fx.room_id
    peer = replace(fx, api_base=stack.api_bases[1])
    async with (
        file_worker(stack.worker),
        fx.client("requester") as requester,
        peer.client("requester") as alternate,
        fx.client("manager") as manager,
        peer.client("outsider") as outsider,
    ):

        async def publish(assignment):
            _, _, candidate = await completed_candidate(fx, assignment)
            published = (
                await checked(
                    requester,
                    "POST",
                    f"{base(fx)}/candidates/{candidate['id']}/publish",
                    201,
                    json={"client_request_id": str(uuid4()), "sha256": candidate["sha256"]},
                )
            ).json()
            data = await checked(alternate, "GET", f"{base(fx)}/{published['id']}/download", 200)
            if sha256(data.content).hexdigest() != candidate["sha256"]:
                raise AssertionError("Published content differed from the reviewed attempt")
            return published

        posted, _ = await command(
            requester,
            room,
            command_input(
                room,
                "room_post",
                uuid4(),
                text="이전 담당 이력 확인",
                audience="room",
                recipientIds=[{"kind": "agent", "id": str(fx.agent_a)}],
                resultFileFormat="markdown",
            ),
        )
        first = UUID(posted["assignmentIds"][0])
        async with asyncio.timeout(120):
            while True:
                async with fx.db() as db:
                    attempt = await db.get_one(RoomAssignment, first)
                    if attempt.status == "completed":
                        task = str(attempt.task_id)
                        break
                await asyncio.sleep(0.25)
        first_file = await publish(first)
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
        agents_path = f"/api/rooms/{room}/agents/"
        old = agents_path + str(fx.agent_a) + "/assignments"
        new = agents_path + str(fx.agent_b) + "/assignments"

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
        next_file = await publish(UUID(new_id))
        earlier = (await items(alternate, old, False))[0]["files"]
        latest = (await items(requester, new, True))[0]["files"]
        if ([f["id"] for f in earlier], [f["id"] for f in latest]) != (
            [first_file["id"]],
            [next_file["id"]],
        ) or first_file["id"] == next_file["id"]:
            raise AssertionError("The assignee file picker mixed the two attempts")
        if await items(requester, old, True) or await items(requester, new, False):
            raise AssertionError("An attempt was attributed to another assignee")
        public = await items(manager, old, False)
        if len(public) != 1 or public[0]["assignment"]["detailAllowed"]:
            raise AssertionError("Room manager gained private work detail")
        await checked(outsider, "GET", old, 404, params={"current": "false"})
        ui = await browser_probe(
            fx,
            stack,
            folder,
            "agent_history_browser",
            [
                str(fx.agent_a),
                old_id,
                new_id,
                first_file["id"],
                next_file["id"],
                first_file["sha256"],
            ],
        )
        await revoke(manager, fx.room_grant_id)
        for item in (first_file, next_file):
            await checked(alternate, "GET", f"{base(fx)}/{item['id']}/download", 404)
        await checked(alternate, "GET", old, 404, params={"current": "false"})
    return {
        "replicas": 2,
        "exact_file_downloads": 2,
        "revoked_file_downloads": 2,
        "old_attempts": 1,
        "new_attempts": 1,
        "cross_agent_attempts": 0,
        "manager_private_detail": False,
        "revoked_status": 404,
        "browser": ui,
    }
