"""Reassign the same task across replicas using one specific published result."""

import asyncio
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from langchain_core.messages import HumanMessage
from app.agent_runtime.checkpoint_messages import checkpoint_messages, run_checkpoint
from app.agent_runtime.checkpointer import get_checkpointer
from app.models.room_work_command import RoomWorkCommand
from room_http import checked
from sqlalchemy import func, select
from timeline_client import command, command_input, post
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun


async def completed(fx: WorkFixture, assignment_id: UUID) -> RoomAssignmentResult:
    async with asyncio.timeout(150):
        while True:
            async with fx.db() as db:
                row = await db.scalar(
                    select(RoomAssignmentResult).where(
                        RoomAssignmentResult.assignment_id == assignment_id
                    )
                )
                state = await db.get_one(RoomAssignment, assignment_id)
                if state.status not in ("queued", "running", "waiting", "completed"):
                    raise AssertionError(
                        f"Assignment ended {state.status}: {state.outcome}"
                    )
                if row and state.status == "completed":
                    return row
            await asyncio.sleep(0.4)


async def successor_for(fx: WorkFixture, start: dict) -> UUID:
    async with asyncio.timeout(100):
        while True:
            async with fx.db() as db:
                control = (
                    await db.scalars(
                        select(RoomWorkCommand).where(
                            RoomWorkCommand.client_request_id
                            == UUID(start["forwardedProps"]["moldy"]["clientRequestId"])
                        )
                    )
                ).one()
                if control.status == "applied" and control.result_assignment_id:
                    return control.result_assignment_id
                assert control.status in {"ready", "stopping"}, control.status
            await asyncio.sleep(0.4)


async def verify(
    fx: WorkFixture,
    stack: TimelineStack,
    folder: Path,
    *,
    browser: bool = False,
    team_lead: bool = False,
) -> dict:
    other = replace(fx, api_base=stack.api_bases[1])
    async with (
        fx.client() as requester,
        other.client() as replay,
        fx.client("manager") as manager,
    ):
        post_receipt = await post(
            requester,
            fx.room_id,
            "E2E_ROOM_PEER_COUNT ALPHA",
            recipient_ids=(fx.agent_a,),
        )
        parent = UUID(post_receipt["assignmentIds"][0])
        first = await completed(fx, parent)
        assert first.was_room_safe and first.body == "Reviewed ALPHA."
        async with fx.db() as db:
            prior = await db.get_one(RoomAssignment, parent)
            task = prior.task_id

        def handoff(result: UUID, version: int):
            return command_input(
                fx.room_id,
                "room_assign",
                uuid4(),
                taskId=str(task),
                expectedAssignmentId=str(parent),
                agentId=str(fx.agent_c),
                handoff={
                    "resultId": str(result),
                    "version": version,
                    "purpose": "review",
                },
            )

        start = handoff(first.id, first.version)
        route = f"/api/rooms/{fx.room_id}/commands"
        await checked(manager, "POST", route, 404, json=start)
        await checked(
            requester, "POST", route, 404, json=handoff(uuid4(), first.version)
        )
        await checked(
            requester, "POST", route, 404, json=handoff(first.id, first.version + 1)
        )
        if browser:
            from timeline_handoff_browser import submit_from_card

            start = await submit_from_card(
                fx, stack, folder, parent, first.id, team_lead=team_lead
            )
        admitted, _ = await command(requester, fx.room_id, start)
        repeated, _ = await command(replay, fx.room_id, start)
        assert admitted == repeated
        assert admitted["workStatus"] in {"applied", "stopping"}
        successor = await successor_for(fx, start)
        assert successor != parent
        final = await completed(fx, successor)
        async with fx.db() as db:
            old = await db.get_one(RoomAssignment, parent)
            new = await db.get_one(RoomAssignment, successor)
            assert (
                not old.is_current
                and new.is_current
                and new.attempt_no == old.attempt_no + 1
            )
            assert (
                new.agent_id == fx.agent_c
                and new.task_id == task
                and new.request_id == old.request_id
            )
            assert first.conversation_id != final.conversation_id
            queued = (
                await db.scalars(
                    select(ConversationRunInput).where(
                        ConversationRunInput.conversation_id == final.conversation_id,
                        ConversationRunInput.source == "room_handoff",
                    )
                )
            ).one()
            assert (
                queued.sender_run_id == first.run_id
                and queued.sender_conversation_id == first.conversation_id
                and queued.sender_task_id == task
            )
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(RoomAssignmentRun)
                    .where(RoomAssignmentRun.request_id == new.request_id)
                )
                == 2
            )
        saver = get_checkpointer()
        saved = await run_checkpoint(
            final.conversation_id,
            final.run_id,
            saver=saver,
            tenant_id=fx.tenant_id,
        )
        assert saved
        messages = await checkpoint_messages(saver, saved)
        inputs = [m.content for m in messages if isinstance(m, HumanMessage)]
        assert len(inputs) == 1 and "Reviewed ALPHA." in str(inputs[0])
        assert "E2E_ROOM_PEER_COUNT" not in str(messages)
        return {
            "task_count": 1,
            "attempts": 2,
            "handoff_inputs": 1,
            "physical_runs": 2,
            "duplicate_inputs": 0,
            "invalid_sources_rejected": 2,
        }
