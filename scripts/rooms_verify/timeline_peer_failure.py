"""A failed peer ends its parked parent without another run or a fabricated reply."""

import asyncio
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import func, select
from timeline_client import command, command_input
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture

from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait
from app.services.room_peer_failure import retire_failed_peer


async def verify(fx: WorkFixture, _stack: TimelineStack, _folder: Path) -> dict:
    async with fx.client() as writer:
        receipt, _ = await command(
            writer,
            fx.room_id,
            command_input(
                fx.room_id,
                "room_post",
                uuid4(),
                text=f"E2E_ROOM_PEER_DELEGATE {fx.agent_b} UNAVAILABLE",
                recipientIds=[{"kind": "agent", "id": str(fx.agent_a)}],
            ),
        )
    parent_id = UUID(receipt["assignmentIds"][0])
    for _ in range(150):
        async with fx.db() as db:
            parent = await db.get_one(RoomAssignment, parent_id)
            if parent.status == "failed":
                peer = (
                    await db.scalars(
                        select(RoomPeerDelegation).where(
                            RoomPeerDelegation.parent_assignment_id == parent.id
                        )
                    )
                ).one()
                assert parent.outcome == "peer_unavailable" and peer.status == "closed"
                child = await db.get_one(RoomAssignment, peer.child_assignment_id)
                assert child.status == "failed"
                wait = await db.get_one(RoomQuestionWait, peer.id)
                assert (
                    wait.status == "canceled"
                    and not wait.answer_encrypted
                    and not wait.resumed_run_id
                )
                assert not await retire_failed_peer(db, fx.actor(), fx.room_id, peer.id)
                assert (
                    await db.scalar(
                        select(func.count())
                        .select_from(RoomAssignmentRun)
                        .where(RoomAssignmentRun.request_id == parent.request_id)
                    )
                    == 2
                )
                return {"child_failures": 1, "parent_resumes": 0, "physical_runs": 2}
        await asyncio.sleep(1)
    raise AssertionError("Failed peer never settled the original assignment")
