"""An explicit untargeted post produces no run until its requester confirms a candidate."""

# ruff: noqa: S101 -- assertions are executable product acceptance conditions.
import asyncio
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from app.models.room_router_call import RoomRouterCall
from app.models.room_work import RoomAssignment, RoomRequest, RoomTask
from app.models.room_work_execution import RoomAssignmentRun
from room_http import checked, revoke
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
    async with (
        fx.client("requester") as writer,
        alternate.client("requester") as other,
        fx.client("manager") as manager,
    ):
        first, _ = await command(writer, room, post)
        replay, _ = await command(other, room, post)
        assert first == replay
        assert "assignmentIds" not in first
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
        own_choices = page.json()["items"][0]["routing_choices"]
        assert str(fx.agent_b) in own_choices["candidate_ids"]
        shared = await checked(
            manager, "GET", f"/api/rooms/{room}/work-items", 200, params={"group": "unassigned"}
        )
        assert shared.json()["items"][0]["routing_choices"] is None
        await revoke(manager, fx.agent_grants[fx.agent_b])
        denied = command_input(
            room,
            "room_assign",
            uuid4(),
            taskId=str(task),
            agentId=str(fx.agent_b),
            expectedAssignmentId=None,
        )
        await checked(other, "POST", f"/api/rooms/{room}/commands", 404, json=denied)
        async with fx.db() as db:
            assert not await db.scalar(
                select(RoomAssignment.id).where(RoomAssignment.task_id == task)
            )
        abandoned, _ = await command(
            writer,
            room,
            command_input(room, "room_post", uuid4(), text="취소할 요청", requestAgent=True),
        )
        close = command_input(
            room, "room_close_request", uuid4(), taskId=abandoned["taskId"], decision="cancel"
        )
        await checked(manager, "POST", f"/api/rooms/{room}/commands", 404, json=close)
        canceled, _ = await command(other, room, close)
        repeat, _ = await command(writer, room, close)
        assert canceled == repeat
        stale = command_input(
            room,
            "room_assign",
            uuid4(),
            taskId=abandoned["taskId"],
            agentId=str(fx.agent_a),
            expectedAssignmentId=None,
        )
        await checked(writer, "POST", f"/api/rooms/{room}/commands", 409, json=stale)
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
        assert again == result
        assert result["workStatus"] == "applied"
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
            routed = await db.get(RoomRequest, UUID(first["requestId"]))
            assert routed and routed.routing_verdict
            assert routed.routing_verdict["confirmed_agent"] == str(fx.agent_a)
            assert routed.routing_verdict["assignment"] == str(attempt)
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
        assert runs == 1
        assert routes == 0
    return {
        "replicas": 2,
        "unassigned_tasks": 1,
        "attempts_before_confirmation": 0,
        "physical_runs": runs,
        "canceled_assignment_status": 409,
        "revoked_candidate_status": 404,
        "peer_choices": None,
        "router_calls": routes,
    }
