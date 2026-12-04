"""Read the same work queues on two replicas and decide a real manager proposal."""

import asyncio
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from room_http import checked, give, revoke
from timeline_client import command, command_input, post
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture

from app.models.room_work import RoomAssignment


async def verify(fx: WorkFixture, stack: TimelineStack, _output: Path) -> dict:
    await stack.worker.stop()
    room = fx.room_id
    peer = replace(fx, api_base=stack.api_bases[1])
    url = f"/api/rooms/{room}/work-items"
    async with (
        fx.client("requester") as requester,
        peer.client("requester") as alternate,
        fx.client("manager") as manager,
        peer.client("outsider") as outsider,
    ):

        async def page(client, group, **params):
            res = await checked(client, "GET", url, 200, params={"group": group, **params})
            if res.headers.get("cache-control") != "private, no-store":
                raise AssertionError("A private work list may be cached")
            return res.json()

        roots = []
        for i in range(3):
            roots.append(
                await post(requester, room, f"담당 배정 검토 {i}", recipient_ids=(fx.agent_a,))
            )
        await checked(outsider, "GET", url, 404, params={"group": "waiting"})
        waiting = await page(requester, "waiting")
        total = waiting["total"]
        if total < 2 or total != len(waiting["items"]):
            raise AssertionError(("Public waiting count differs from visible attempts", waiting))
        ids = set()
        for offset in range(total):
            slice_ = await page(alternate, "waiting", offset=offset, limit=1)
            if slice_["total"] != total or len(slice_["items"]) != 1:
                raise AssertionError("Pagination changed the authorized count")
            ids.add(slice_["items"][0]["target_id"])
        if ids != {item["target_id"] for item in waiting["items"]}:
            raise AssertionError("Paged queue lost an attempt")
        if any(item["detail_allowed"] for item in (await page(manager, "waiting"))["items"]):
            raise AssertionError("The manager gained the requester's private detail")
        if (await page(alternate, "unassigned"))["total"] != 0:
            raise AssertionError("An assigned request counted as unassigned")
        assigned = roots[0]["assignmentIds"][0]
        async with fx.db() as db:
            row = await db.get_one(RoomAssignment, UUID(assigned))
            task = str(row.task_id)
        target = {"taskId": task, "expectedAssignmentId": assigned}
        proposed, _ = await command(
            manager,
            room,
            command_input(room, "room_assign", uuid4(), **target, agentId=str(fx.agent_b)),
        )
        proposal = proposed["proposalId"]

        async def check_decisions(client, expected):
            result = await page(client, "decisions", limit=1)
            items = [(item["kind"], item["target_id"]) for item in result["items"]]
            if result["total"] != len(expected) or items != expected:
                raise AssertionError(("Decision authority or count changed", result))

        await check_decisions(alternate, [("proposal", proposal)])
        await check_decisions(manager, [])
        await revoke(manager, fx.agent_grants[fx.agent_b])
        await check_decisions(alternate, [])
        fx.agent_grants[fx.agent_b] = await give(
            manager, "agent", str(fx.agent_b), "user", str(fx.requester_id), "consumer"
        )
        # Agent sharing can return while its OpenFGA projection is still pending.
        async with asyncio.timeout(30):
            while True:
                roster = (await checked(requester, "GET", f"/api/rooms/{room}/authors", 200)).json()
                if any(
                    p["id"] == str(fx.agent_b) and p["canRequest"] for p in roster["participants"]
                ):
                    break
                await asyncio.sleep(0.25)
        await check_decisions(requester, [("proposal", proposal)])
        await command(
            requester,
            room,
            command_input(
                room,
                "room_decide_assignment",
                uuid4(),
                **target,
                proposalId=proposal,
                decision="reject",
            ),
        )
        await check_decisions(alternate, [])
        await revoke(manager, fx.room_grant_id)
        await checked(alternate, "GET", url, 404, params={"group": "waiting"})
    return {
        "replicas": 2,
        "public_waiting_attempts": total,
        "unique_paged_attempts": len(ids),
        "requester_proposal_count": 1,
        "manager_decisions": 0,
        "revoked_target_decisions": 0,
        "rejected_proposal_count": 0,
        "post_revocation_status": 404,
    }
