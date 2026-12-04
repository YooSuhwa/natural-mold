"""Verify a three-agent question chain and the tool offered to its last agent."""

import asyncio
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment
from timeline_client import post
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, _stack: TimelineStack, _folder: Path) -> dict:
    async with fx.client() as requester:
        receipt = await post(
            requester,
            fx.room_id,
            f"E2E_ROOM_PEER_DELEGATE {fx.agent_b} VIA {fx.agent_c}",
            recipient_ids=(fx.agent_a,),
        )
    request = UUID(receipt["requestId"])
    async with asyncio.timeout(180):
        while True:
            async with fx.db() as db:
                states = (
                    await db.scalars(
                        select(RoomAssignment).where(
                            RoomAssignment.request_id == request
                        )
                    )
                ).all()
                assert not any(
                    s.status in ("failed", "canceled", "rejected") for s in states
                ), [(s.status, s.outcome) for s in states]
                if len(states) == 3 and all(s.status == "completed" for s in states):
                    peers = (
                        await db.scalars(
                            select(RoomPeerDelegation)
                            .where(RoomPeerDelegation.request_id == request)
                            .order_by(RoomPeerDelegation.depth)
                        )
                    ).all()
                    assert [(p.depth, p.target_agent_id, p.status) for p in peers] == [
                        (1, fx.agent_b, "delivered"),
                        (2, fx.agent_c, "delivered"),
                    ]
                    outputs = dict(
                        (
                            await db.execute(
                                select(
                                    RoomAssignmentResult.assignment_id,
                                    RoomAssignmentResult.body,
                                ).where(RoomAssignmentResult.request_id == request)
                            )
                        ).tuples().all()
                    )
                    leaf = "Further peer tool absent."
                    assert outputs == {
                        peers[1].child_assignment_id: leaf,
                        peers[0].child_assignment_id: "Peer answer received: " + leaf,
                        UUID(
                            receipt["assignmentIds"][0]
                        ): "Peer answer received: Peer answer received: " + leaf,
                    }
                    return {
                        "completed_assignments": 3,
                        "peer_depths": [1, 2],
                        "third_delegations": 0,
                        "verified_replies": 2,
                    }
            await asyncio.sleep(0.5)
