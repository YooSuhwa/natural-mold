"""Cancel the parked parent while its child is inside the scripted provider."""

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


async def verify(fx: WorkFixture, stack: TimelineStack, _folder: Path) -> dict:
    observations = stack.logs / "observations"
    barrier = observations / "hold-browser-peer"
    barrier.touch(mode=0o600, exist_ok=False)
    try:
        async with fx.client() as writer:
            post, _ = await command(
                writer,
                fx.room_id,
                command_input(
                    fx.room_id,
                    "room_post",
                    uuid4(),
                    text=f"E2E_ROOM_PEER_DELEGATE {fx.agent_b} ALPHA",
                    recipientIds=[{"kind": "agent", "id": str(fx.agent_a)}],
                ),
            )
            parent_id = UUID(post["assignmentIds"][0])
            for _ in range(90):
                if (observations / "browser-peer-entered").is_file():
                    break
                await asyncio.sleep(1)
            else:
                raise AssertionError("The child never reached the provider")
            canceled, _ = await command(
                writer,
                fx.room_id,
                command_input(
                    fx.room_id, "room_cancel", uuid4(), assignmentId=str(parent_id)
                ),
            )
            assert canceled["status"] in ("applied", "accepted", "stopping")
    finally:
        barrier.unlink(missing_ok=True)
    for _ in range(120):
        async with fx.db() as db:
            peer = await db.scalar(
                select(RoomPeerDelegation).where(
                    RoomPeerDelegation.parent_assignment_id == parent_id
                )
            )
            parent = await db.get_one(RoomAssignment, parent_id)
            if (
                peer is not None
                and peer.status == "closed"
                and parent.status == "canceled"
            ):
                child = await db.get_one(RoomAssignment, peer.child_assignment_id)
                if child.status in ("completed", "canceled", "failed", "rejected"):
                    wait = await db.get_one(RoomQuestionWait, peer.id)
                    assert not wait.resumed_run_id and not wait.answer_encrypted
                    assert (
                        await db.scalar(
                            select(func.count())
                            .select_from(RoomAssignmentRun)
                            .where(RoomAssignmentRun.assignment_id == parent_id)
                        )
                        == 1
                    )
                    return {
                        "parent_canceled": 1,
                        "child_calls_started": 1,
                        "parent_resumes": 0,
                    }
        await asyncio.sleep(1)
    raise AssertionError("Cancel did not retire the peer wait")
