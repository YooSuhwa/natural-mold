"""Cancel a waiting parent after its child finishes, before the reply recovery sweep."""

import asyncio
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import func, select, text

from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait
from app.scheduler import _SCHEDULER_ADVISORY_LOCK_ID
from app.services.room_peer_recovery import recover_parked_peer_children
from app.services.room_result_recovery import recover_room_result
from room_http import checked
from timeline_client import command, command_input, post
from timeline_peer_delegation import verify_turn
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, _folder: Path) -> dict:
    reciprocal = await asyncio.gather(
        verify_turn(fx, stack, sender=fx.agent_a, target=fx.agent_b),
        verify_turn(fx, stack, role="manager", sender=fx.agent_b, target=fx.agent_a),
    )
    assert all(
        row["parent_resumes"] == 1 and row["child_replies"] == 1 for row in reciprocal
    )
    fx = await fx.sibling_room()
    files = stack.logs / "observations"
    hold = files / "hold-browser-peer"
    hold.touch(mode=0o600, exist_ok=False)
    try:
        async with fx.client() as requester:
            receipt = await post(
                requester,
                fx.room_id,
                f"E2E_ROOM_PEER_DELEGATE {fx.agent_b} ALPHA",
                recipient_ids=(fx.agent_a,),
            )
        parent = UUID(receipt["assignmentIds"][0])
        async with asyncio.timeout(100):
            while not (files / "browser-peer-entered").is_file():
                await asyncio.sleep(0.1)
        await asyncio.gather(stack.stop_replica(0), stack.stop_replica(1))
        # Own the scheduler election in this isolated database while the actual jobs worker
        # commits. The normal recovery services below then run in a deterministic order.
        async with fx.db() as election:
            assert await election.scalar(
                text("SELECT pg_try_advisory_xact_lock(:key)"),
                {"key": _SCHEDULER_ADVISORY_LOCK_ID},
            )
            hold.unlink()
            await stack.start_replica(0)
            await stack.start_replica(1)
            async with asyncio.timeout(90):
                while True:
                    async with fx.db() as db:
                        peer = (
                            await db.scalars(
                                select(RoomPeerDelegation).where(
                                    RoomPeerDelegation.parent_assignment_id == parent
                                )
                            )
                        ).one()
                        child = await db.get_one(
                            RoomAssignment, peer.child_assignment_id
                        )
                        if child.status == "completed":
                            run = (
                                await db.scalars(
                                    select(RoomAssignmentRun.run_id).where(
                                        RoomAssignmentRun.assignment_id == child.id
                                    )
                                )
                            ).one()
                            break
                        assert child.status not in ("failed", "rejected", "canceled")
                    await asyncio.sleep(0.2)
            assert await recover_room_result(fx.actor(), run)
            async with fx.client() as requester:
                await command(
                    requester,
                    fx.room_id,
                    command_input(
                        fx.room_id, "room_cancel", uuid4(), assignmentId=str(parent)
                    ),
                )
            await recover_parked_peer_children()
            await recover_parked_peer_children()
            async with fx.db() as db:
                wait = await db.get_one(RoomQuestionWait, peer.id)
                assert wait.resumed_run_id is None and wait.answer_encrypted is None
                assert (
                    await db.scalar(
                        select(func.count())
                        .select_from(RoomAssignmentRun)
                        .where(RoomAssignmentRun.assignment_id == parent)
                    )
                    == 1
                )
            for viewer in ("requester", "manager"):
                other = replace(fx, api_base=stack.api_bases[1])
                async with other.client(viewer) as client:
                    snapshot = (
                        await checked(
                            client,
                            "GET",
                            f"/api/rooms/{fx.room_id}/history",
                            200,
                            params={
                                "thread": receipt["messageId"],
                                "around": receipt["messageId"],
                            },
                        )
                    ).json()
                    (card,) = [
                        row
                        for row in snapshot["assignments"]
                        if row["id"] == str(parent)
                    ]
                    exchanges = card.get("peerExchanges", [])
                    if viewer == "requester":
                        (late,) = exchanges
                        assert (
                            late["late"]
                            and not late["replied"]
                            and late["reply"] == "Reviewed ALPHA."
                        )
                    else:
                        assert exchanges == []
    finally:
        hold.unlink(missing_ok=True)
    return {
        "reciprocal_requests": 2,
        "late_replies": 1,
        "parent_resumes_after_cancel": 0,
        "private_replies_to_manager": 0,
    }
