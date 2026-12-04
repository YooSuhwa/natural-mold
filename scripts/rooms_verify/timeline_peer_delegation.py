"""Exercise the real Room queue, two workers' turns, and one private peer reply."""

# ruff: noqa: S101 -- executable acceptance checks against isolated product services.
import asyncio
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select
from timeline_browser_server import BrowserServer
from timeline_client import command, command_input
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture

from app.models.conversation_run import ConversationRun
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait


async def verify(fx: WorkFixture, stack: TimelineStack, _folder: Path) -> dict:
    return await verify_turn(fx, stack)


async def verify_turn(
    fx: WorkFixture,
    stack: TimelineStack,
    decision: str | None = None,
    server: BrowserServer | None = None,
) -> dict:
    post = command_input(
        fx.room_id,
        "room_post",
        uuid4(),
        text=f"E2E_ROOM_PEER_DELEGATE {fx.agent_b}",
        recipientIds=[{"kind": "agent", "id": str(fx.agent_a)}],
    )
    async with (
        fx.client() as writer,
        replace(fx, api_base=stack.api_bases[1]).client() as other,
    ):
        receipt, _ = await command(writer, fx.room_id, post)
        replay, _ = await command(other, fx.room_id, post)
        assert receipt == replay
        assert len(receipt["assignmentIds"]) == 1
    parent_id = UUID(receipt["assignmentIds"][0])
    request = UUID(receipt["requestId"])
    if decision:
        from timeline_peer_approval import decide

        await decide(fx, stack, parent_id, decision, server)
    for _ in range(180):
        async with fx.db() as db:
            states = (
                await db.execute(
                    select(
                        RoomAssignment.id,
                        RoomAssignment.status,
                        RoomAssignment.wait_reason,
                        RoomAssignment.outcome,
                    ).where(RoomAssignment.request_id == request)
                )
            ).all()
            peer = await db.scalar(
                select(RoomPeerDelegation).where(
                    RoomPeerDelegation.parent_assignment_id == parent_id
                )
            )
            results = (
                await db.execute(
                    select(
                        RoomAssignmentResult.assignment_id,
                        RoomAssignmentResult.body,
                        RoomAssignmentResult.was_room_safe,
                    ).where(RoomAssignmentResult.request_id == request)
                )
            ).all()
            details = [(s.status, s.wait_reason, s.outcome) for s in states]
            if decision == "reject" and peer is not None and peer.status == "closed":
                assert len(states) == 1 and states[0].status == "rejected"
                assert peer.child_task_id is None and not results
                return {"rejected": 1, "child_assignments": 0}
            if any(s.status in {"failed", "rejected", "canceled"} for s in states):
                runs = (
                    await db.execute(
                        select(ConversationRun.status, ConversationRun.error_code)
                        .join(
                            RoomAssignmentRun,
                            RoomAssignmentRun.run_id == ConversationRun.id,
                        )
                        .where(RoomAssignmentRun.request_id == request)
                    )
                ).all()
                raise AssertionError(
                    f"Room assignment did not finish: {details}; runs={runs}"
                )
            if peer is not None and len(results) == 2 and peer.status == "delivered":
                assert len(states) == 2
                assert all(s.status == "completed" for s in states)
                bodies = {r.assignment_id: r.body for r in results}
                assert bodies[peer.child_assignment_id] == "Seven reviewed records."
                assert (
                    bodies[parent_id] == "Peer answer received: Seven reviewed records."
                )
                assert all(not r.was_room_safe for r in results)
                runs = (
                    await db.execute(
                        select(
                            RoomAssignmentRun.assignment_id,
                            ConversationRun.id,
                            ConversationRun.parent_run_id,
                            ConversationRun.conversation_id,
                        )
                        .join(
                            ConversationRun,
                            ConversationRun.id == RoomAssignmentRun.run_id,
                        )
                        .where(RoomAssignmentRun.request_id == request)
                    )
                ).all()
                wait = await db.get_one(RoomQuestionWait, peer.id)
                assert len(runs) == 3
                assert len({r.conversation_id for r in runs}) == 2
                assert wait.status == "resumed"
                assert wait.answer_encrypted is None
                assert [(r.id, r.parent_run_id) for r in runs if r.parent_run_id] == [
                    (wait.resumed_run_id, peer.parent_run_id)
                ]
                return {
                    "assignments": 2,
                    "worker_runs": 3,
                    "child_replies": 1,
                    "parent_resumes": 1,
                    "public_results": 0,
                    "replicas": 2,
                }
        await asyncio.sleep(1)
    raise AssertionError(
        f"Peer reply timeout: {details}, {peer.status if peer else None}"
    )
