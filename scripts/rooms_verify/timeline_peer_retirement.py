"""Exercise expiry and live revocation while the original peer approval is pending."""

import asyncio
from dataclasses import replace
from pathlib import Path
from uuid import UUID

from sqlalchemy import func, select

from app.approvals.inbox import expire_due
from app.models.approval_request import ApprovalRequest
from app.models.resource_policy import ResourcePolicy
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait
from room_http import checked, revoke
from timeline_client import post
from timeline_stack import TimelineStack
from work_approval import APPROVE, _clock
from work_approval_access import permission
from work_fixtures import WorkFixture


async def pending(fx: WorkFixture, assignment_id: UUID) -> dict:
    async with asyncio.timeout(120):
        while True:
            async with fx.db() as db:
                row = await db.scalar(
                    select(ApprovalRequest).where(
                        ApprovalRequest.room_assignment_id == assignment_id,
                        ApprovalRequest.source == "room",
                        ApprovalRequest.status == "pending",
                    )
                )
                if row:
                    return dict(
                        approval=row.id,
                        assignment=assignment_id,
                        run_id=row.run_id,
                        interrupt_id=row.interrupt_id,
                    )
            await asyncio.sleep(0.25)


async def check(fx: WorkFixture, stack: TimelineStack, *, expired: bool) -> None:
    other = replace(fx, api_base=stack.api_bases[1])
    async with fx.client("manager") as manager, other.client() as requester:
        receipt = await post(
            requester,
            fx.room_id,
            f"E2E_ROOM_PEER_DELEGATE {fx.agent_b}",
            recipient_ids=(fx.agent_a,),
        )
        assignment = UUID(receipt["assignmentIds"][0])
        wait = await pending(fx, assignment)
        path = f"/api/approvals/{wait['approval']}/decision"
        if expired:
            await _clock(fx, wait)
            await expire_due()
            await checked(requester, "POST", path, 409, json=APPROVE)
        else:
            await revoke(manager, fx.room_grant_id)
            await permission(fx, "can_view", f"room:{fx.room_id}", False)
            await checked(requester, "POST", path, 404, json=APPROVE)
        async with fx.db("manager") as db:
            peer = (
                await db.scalars(
                    select(RoomPeerDelegation).where(
                        RoomPeerDelegation.parent_assignment_id == assignment
                    )
                )
            ).one()
            native = await db.get_one(RoomQuestionWait, peer.id)
            parent = await db.get_one(RoomAssignment, assignment)
            if expired:
                assert peer.status == "closed" and parent.outcome == "approval_expired"
            assert peer.child_task_id is None and peer.child_assignment_id is None
            assert not native.resumed_run_id and not native.answer_encrypted
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(RoomAssignmentRun)
                    .where(RoomAssignmentRun.request_id == parent.request_id)
                )
                == 1
            )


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
    await check(fx, stack, expired=True)
    await check(await fx.sibling_room(), stack, expired=False)
    return {"expired": 1, "revoked": 1, "new_children": 0, "resumed_parents": 0}
