"""Request a decision before starting a peer, with real inbox and queue processes."""

# ruff: noqa: S101 -- product acceptance assertions.
import asyncio
from dataclasses import replace
from pathlib import Path
from uuid import UUID

from room_http import checked
from sqlalchemy import select
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture

from app.models.approval_request import ApprovalRequest
from app.models.resource_policy import ResourcePolicy
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment


async def decide(
    fx: WorkFixture, stack: TimelineStack, parent: UUID, decision: str
) -> None:
    for _ in range(120):
        async with fx.db() as db:
            rows = (
                await db.execute(
                    select(
                        RoomAssignment.wait_reason,
                        ApprovalRequest.id,
                        RoomPeerDelegation.child_task_id,
                    )
                    .join(
                        ApprovalRequest,
                        ApprovalRequest.room_assignment_id == RoomAssignment.id,
                    )
                    .join(
                        RoomPeerDelegation,
                        RoomPeerDelegation.parent_assignment_id == RoomAssignment.id,
                    )
                    .where(
                        RoomAssignment.id == parent, ApprovalRequest.status == "pending"
                    )
                )
            ).all()
            if rows:
                (row,) = rows
                assert row.wait_reason == "peer_approval" and row.child_task_id is None
                path = f"/api/approvals/{row.id}/decision"
                break
            assignment = await db.get_one(RoomAssignment, parent)
            if assignment.status in ("completed", "failed", "rejected"):
                from app.models.conversation_run import ConversationRun
                from app.models.room_work_execution import RoomAssignmentRun

                codes = (
                    await db.execute(
                        select(ConversationRun.status, ConversationRun.error_code)
                        .join(
                            RoomAssignmentRun,
                            RoomAssignmentRun.run_id == ConversationRun.id,
                        )
                        .where(RoomAssignmentRun.assignment_id == parent)
                    )
                ).all()
                raise AssertionError(
                    f"Pending review ended {assignment.status} {assignment.outcome} {codes}"
                )
        await asyncio.sleep(1)
    else:
        raise AssertionError("The peer approval was not recorded")
    body = {"decisions": [{"type": decision}]}
    async with fx.client("manager") as manager, fx.client("outsider") as outsider:
        for client in (manager, outsider):
            await checked(client, "POST", path, 404, json=body)
    async with (
        replace(fx, api_base=stack.api_bases[1]).client() as decider,
        fx.client() as replay,
    ):
        detail_path = f"/api/rooms/{fx.room_id}/assignments/{parent}/snapshot"
        detail = (await checked(decider, "GET", detail_path, 200)).json()
        (approval,) = [
            item["approval"] for item in detail["items"] if item.get("approval")
        ]
        assert approval["tool"] == "ask_room_agent"
        assert (
            approval["peer"]["targetName"]
            and approval["peer"]["question"] == "E2E_ROOM_PEER_COUNT"
        )
        async with fx.client("manager") as manager:
            await checked(manager, "GET", detail_path, 404)
        response = await checked(decider, "POST", path, 200, json=body)
        assert response.json()["status"] == (
            "approved" if decision == "approve" else "rejected"
        )
        await checked(replay, "POST", path, 409, json=body)


async def verify(fx: WorkFixture, stack: TimelineStack, _folder: Path) -> dict:
    from timeline_peer_delegation import verify_turn

    async with fx.db() as db:
        db.add(
            ResourcePolicy(
                tenant_id=fx.tenant_id,
                resource_key=f"agent:{fx.agent_b}",
                default_mode="always",
                allowed_modes=["always"],
            )
        )
        await db.commit()
    return {
        "rejection": await verify_turn(fx, stack, "reject"),
        "approval": await verify_turn(fx, stack, "approve"),
    }
