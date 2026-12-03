"""An explicit untargeted post produces no run until its requester confirms a candidate."""

# ruff: noqa: S101 -- assertions are executable product acceptance conditions.
import asyncio
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from app.models.room_router_call import RoomRouterCall
from app.models.room_work import RoomAssignment, RoomTask
from app.models.room_work_execution import RoomAssignmentRun
from room_http import checked
from sqlalchemy import func, select
from timeline_client import command, command_input
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, _folder: Path) -> dict:
    room = fx.room_id
    alternate = replace(fx, api_base=stack.api_bases[1])
    post = command_input(
        room, "room_post", uuid4(), text="환불 사유를 정리해 주세요", requestAgent=True
    )
    async with fx.client("requester") as writer, alternate.client("requester") as other:
        first, _ = await command(writer, room, post)
        replay, _ = await command(other, room, post)
        assert first == replay and "assignmentIds" not in first
        task = UUID(first["taskId"])
        async with fx.db() as db:
            assert await db.scalar(select(RoomTask.id).where(RoomTask.id == task)) == task
            assert not await db.scalar(
                select(RoomAssignment.id).where(RoomAssignment.task_id == task)
            )
        page = await checked(
            other, "GET", f"/api/rooms/{room}/work-items", 200, params={"group": "unassigned"}
        )
        assert [x["task_id"] for x in page.json()["items"]] == [str(task)]
        confirm = command_input(
            room,
            "room_assign",
            uuid4(),
            taskId=str(task),
            agentId=str(fx.agent_a),
            expectedAssignmentId=None,
        )
        result, _ = await command(other, room, confirm)
        again, _ = await command(writer, room, confirm)
        assert again == result and result["workStatus"] == "applied"
        attempt = UUID(result["assignmentId"])
        async with asyncio.timeout(60):
            while True:
                async with fx.db() as db:
                    status = await db.scalar(
                        select(RoomAssignment.status).where(
                            RoomAssignment.id == attempt, RoomAssignment.task_id == task
                        )
                    )
                if status == "completed":
                    break
                if status in ("rejected", "failed", "canceled"):
                    raise AssertionError(f"Confirmed assignment ended as {status}")
                await asyncio.sleep(0.2)
        async with fx.db() as db:
            runs = await db.scalar(
                select(func.count())
                .select_from(RoomAssignmentRun)
                .where(RoomAssignmentRun.assignment_id == attempt)
            )
            routes = await db.scalar(
                select(func.count())
                .select_from(RoomRouterCall)
                .where(RoomRouterCall.request_id == UUID(first["requestId"]))
            )
        assert runs == 1 and routes == 0
    return {
        "replicas": 2,
        "unassigned_tasks": 1,
        "attempts_before_confirmation": 0,
        "physical_runs": runs,
        "router_calls": routes,
    }
