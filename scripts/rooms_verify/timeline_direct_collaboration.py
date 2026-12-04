"""Compare explicit opinions with a final result that waits for approved materials."""

import asyncio
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import func, select

from app.models.room_router_call import RoomRouterCall
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from room_http import checked
from timeline_client import command, command_input, post
from timeline_handoff import completed
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def wait_plan(fx: WorkFixture, root_id: UUID, state: str) -> list[RoomAssignment]:
    async with asyncio.timeout(150):
        while True:
            async with fx.db() as db:
                root = await db.get_one(RoomRequest, root_id)
                run = (root.routing_verdict or {}).get("plan_run") or {}
                observed = root.plan_state
                if state == "awaiting_publication" and run.get("awaiting_publication"):
                    observed = state
                if observed == state:
                    return list(
                        await db.scalars(
                            select(RoomAssignment)
                            .where(RoomAssignment.request_id == root_id)
                            .order_by(RoomAssignment.created_at)
                        )
                    )
                assert observed == "running", (observed, state)
            await asyncio.sleep(0.4)


async def verify(fx: WorkFixture, stack: TimelineStack, _folder: Path) -> dict:
    other = replace(fx, api_base=stack.api_bases[1])
    async with (
        fx.client() as user,
        other.client() as replica,
        fx.client("manager") as manager,
    ):
        opinions = await post(
            user,
            fx.room_id,
            "E2E_ROOM_HANDOFF_STABLE",
            recipient_ids=(fx.agent_a, fx.agent_b),
        )
        assert len(opinions["assignmentIds"]) == 2
        await asyncio.gather(
            *(completed(fx, UUID(i)) for i in opinions["assignmentIds"])
        )
        roots = [UUID(opinions["requestId"])]
        for remove_recipient in (False, True):
            body = command_input(
                fx.room_id,
                "room_post",
                uuid4(),
                text="E2E_ROOM_HANDOFF_STABLE",
                recipientIds=[
                    {"kind": "agent", "id": str(a)}
                    for a in (fx.agent_a, fx.agent_b, fx.agent_c)
                ],
                aggregateAgentId=str(fx.agent_c),
            )
            receipt, _ = await command(user, fx.room_id, body)
            assert (await command(replica, fx.room_id, body))[0] == receipt
            root = UUID(receipt["requestId"])
            roots.append(root)
            before = await wait_plan(fx, root, "awaiting_publication")
            assert {a.agent_id for a in before} == {fx.agent_a, fx.agent_b} and len(
                before
            ) == 2
            private = await completed(
                fx, next(a.id for a in before if a.agent_id == fx.agent_b)
            )
            assert not private.was_room_safe and private.approved_receipt_id is None
            if remove_recipient:
                await checked(
                    manager,
                    "DELETE",
                    f"/api/rooms/{fx.room_id}/agents/{fx.agent_c}",
                    204,
                )
                stopped = await wait_plan(fx, root, "stopped")
                assert len(stopped) == 2 and fx.agent_c not in [
                    a.agent_id for a in stopped
                ]
                continue
            await command(
                user,
                fx.room_id,
                command_input(
                    fx.room_id,
                    "room_publish",
                    uuid4(),
                    assignmentId=str(private.assignment_id),
                    resultId=str(private.id),
                    expectedVersion=private.version,
                ),
            )
            after = await wait_plan(fx, root, "completed")
            assert len(after) == 3 and after[-1].agent_id == fx.agent_c
            final = await completed(fx, after[-1].id)
            assert final.was_room_safe and final.body
        async with fx.db() as db:
            calls = await db.scalar(
                select(func.count())
                .select_from(RoomRouterCall)
                .where(RoomRouterCall.request_id.in_(roots))
            )
            counts = dict(
                (
                    await db.execute(
                        select(RoomAssignmentRun.request_id, func.count())
                        .where(RoomAssignmentRun.request_id.in_(roots))
                        .group_by(RoomAssignmentRun.request_id)
                    )
                ).tuples().all()
            )
            assert calls == 0 and [counts[root] for root in roots] == [2, 3, 2]
    return {
        "direct_router_calls": 0,
        "opinion_runs": 2,
        "synthesis_runs": 3,
        "private_contribution_required_publication": True,
        "revoked_successor_runs": 0,
    }
