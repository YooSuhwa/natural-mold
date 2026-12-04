"""Prove a repeated result, a disabled target, and a spent root do not create another run."""

from pathlib import Path
from uuid import UUID, uuid4

from room_http import checked
from sqlalchemy import func, select
from timeline_client import command, command_input, post
from timeline_handoff import completed, successor_for
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture

from app.models.resource_policy import ResourcePolicy
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun


async def verify(fx: WorkFixture, _stack: TimelineStack, _folder: Path) -> dict:
    route = f"/api/rooms/{fx.room_id}/commands"
    async with fx.client() as requester:
        receipt = await post(
            requester,
            fx.room_id,
            "E2E_ROOM_HANDOFF_STABLE",
            recipient_ids=(fx.agent_a,),
        )
        parent = UUID(receipt["assignmentIds"][0])
        root = await completed(fx, parent)
        async with fx.db() as db:
            old = await db.get_one(RoomAssignment, parent)

        def handoff(result, target, **kwargs):
            return command_input(
                fx.room_id,
                "room_assign",
                uuid4(),
                taskId=str(old.task_id),
                expectedAssignmentId=str(result.assignment_id),
                agentId=str(target),
                handoff={
                    "resultId": str(result.id),
                    "version": result.version,
                    "purpose": "review",
                    **kwargs,
                },
            )

        start = handoff(root, fx.agent_c)
        await command(requester, fx.room_id, start)
        successor = await completed(fx, await successor_for(fx, start))
        assert successor.body == root.body and not successor.was_room_safe
        await checked(
            requester, "POST", route, 404, json=handoff(successor, fx.agent_c)
        )
        await command(
            requester,
            fx.room_id,
            command_input(
                fx.room_id,
                "room_publish",
                uuid4(),
                assignmentId=str(successor.assignment_id),
                resultId=str(successor.id),
                expectedVersion=successor.version,
            ),
        )
        denied = await checked(
            requester, "POST", route, 409, json=handoff(successor, fx.agent_c)
        )
        assert "ROOM_HANDOFF_NO_PROGRESS" in str(denied.json())
        async with fx.db() as db:
            db.add(
                ResourcePolicy(
                    tenant_id=fx.tenant_id,
                    resource_key=f"agent:{fx.agent_b}",
                    enabled=False,
                )
            )
            await db.commit()
        await checked(
            requester, "POST", route, 422, json=handoff(successor, fx.agent_b)
        )
        async with fx.db() as db:
            request = await db.get_one(RoomRequest, old.request_id)
            request.max_assignments = 2
            await db.commit()
        await checked(
            requester, "POST", route, 409, json=handoff(successor, fx.agent_a)
        )
        async with fx.db() as db:
            count = await db.scalar(
                select(func.count())
                .select_from(RoomAssignmentRun)
                .where(RoomAssignmentRun.request_id == old.request_id)
            )
            assert count == 2
        return {
            "unpublished_denied": True,
            "no_progress_denied": True,
            "company_disabled_denied": True,
            "budget_denied": True,
            "additional_runs": 0,
        }
