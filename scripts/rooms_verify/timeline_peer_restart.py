"""Kill the worker after its native approval slot commits and finish on its replacement."""

import asyncio
from pathlib import Path

from sqlalchemy import select

from app.models.approval_request import ApprovalRequest
from app.models.resource_policy import ResourcePolicy
from app.models.room_work import RoomAssignment
from timeline_peer_approval import decide
from timeline_peer_delegation import verify_turn
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, _folder: Path) -> dict:
    async with fx.db() as db:
        db.add(
            ResourcePolicy(
                tenant_id=fx.tenant_id,
                resource_key=f"agent:{fx.agent_b}",
                default_mode="always",
                allowed_modes=["always"],
            )
        )
    async with asyncio.TaskGroup() as tasks:
        turn = tasks.create_task(verify_turn(fx, stack))
        async with asyncio.timeout(120):
            while True:
                async with fx.db() as db:
                    parent = await db.scalar(
                        select(ApprovalRequest.room_assignment_id)
                        .join(
                            RoomAssignment,
                            RoomAssignment.id == ApprovalRequest.room_assignment_id,
                        )
                        .where(
                            RoomAssignment.room_id == fx.room_id,
                            ApprovalRequest.status == "pending",
                        )
                    )
                    if parent:
                        break
                await asyncio.sleep(0.1)
        await stack.worker.stop(kill=True)
        assert stack.worker.history[-1]["forced"]
        await stack.worker.start()
        await decide(fx, stack, parent, "approve", None)
    return {**turn.result(), "workers_killed_after_wait_commit": 1}
