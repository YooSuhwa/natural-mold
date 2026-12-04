"""Six selected published materials and six explicit handoffs on one logical task."""

from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select
from timeline_client import command, command_input, post
from timeline_handoff import completed, successor_for
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture

from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun


async def verify(fx: WorkFixture, _stack: TimelineStack, _folder: Path) -> dict:
    async with fx.client() as requester:
        results = []
        for number in range(1, 8):
            receipt = await post(
                requester,
                fx.room_id,
                f"E2E_ROOM_HANDOFF_SAMPLE {number}",
                recipient_ids=(fx.agent_a,),
            )
            assigned = UUID(receipt["assignmentIds"][0])
            result = await completed(fx, assigned)
            assert result.was_room_safe and result.body == f"Evidence item {number}."
            results.append(result)
        first = result = results[0]
        async with fx.db() as db:
            task = (await db.get_one(RoomAssignment, first.assignment_id)).task_id
        materials = [
            {"resultId": str(r.id), "version": r.version} for r in results[1:6]
        ]
        targets = [
            fx.agent_b,
            fx.agent_c,
            fx.agent_a,
            fx.agent_b,
            fx.agent_c,
            fx.agent_c,
        ]
        stages = ["investigate", "draft", "review", "draft", "review", "aggregate"]
        for index, (target, purpose) in enumerate(zip(targets, stages, strict=True), 1):
            start = command_input(
                fx.room_id,
                "room_assign",
                uuid4(),
                taskId=str(task),
                agentId=str(target),
                expectedAssignmentId=str(result.assignment_id),
                handoff={
                    "resultId": str(result.id),
                    "version": result.version,
                    "purpose": purpose,
                    "materials": materials if index == 1 else [],
                },
            )
            await command(requester, fx.room_id, start)
            successor = await successor_for(fx, start)
            result = await completed(fx, successor)
            expected = (
                " ".join(f"Evidence item {i}." for i in range(1, 7))
                + f" Review pass {index}."
            )
            assert result.body == expected and not result.was_room_safe
            assert result.conversation_id != first.conversation_id
            release = command_input(
                fx.room_id,
                "room_publish",
                uuid4(),
                assignmentId=str(successor),
                resultId=str(result.id),
                expectedVersion=result.version,
            )
            await command(requester, fx.room_id, release)
        async with fx.db() as db:
            attempts = (
                await db.scalars(
                    select(RoomAssignment)
                    .where(RoomAssignment.task_id == task)
                    .order_by(RoomAssignment.attempt_no)
                )
            ).all()
            assert len(attempts) == 7 and [a.id for a in attempts if a.is_current] == [
                result.assignment_id
            ]
            assert [a.agent_id for a in attempts[1:]] == targets
            physical = (
                await db.scalars(
                    select(RoomAssignmentRun).where(RoomAssignmentRun.task_id == task)
                )
            ).all()
            assert len(physical) == len({r.conversation_id for r in physical}) == 7
        return {
            "selected_materials": 6,
            "unselected_materials_in_output": 0,
            "handoffs": 6,
            "same_recipient_final_handoff": True,
            "physical_runs": 7,
            "current_final_attempts": 1,
        }
