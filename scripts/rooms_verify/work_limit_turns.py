"""Check one original requester message across fan-out and subsequent reassignment."""

# ruff: noqa: S101 -- assertions define the acceptance criteria.

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import select
from work_proposals import command
from work_target_delivery import attempts, completed
from work_targets import successor

from app.models.room_work import RoomRequest
from app.models.room_work_execution import RoomAssignmentRun

if TYPE_CHECKING:
    from work_fixtures import WorkFixture


async def _turns(room: WorkFixture, request_id: UUID) -> tuple[list[str], int]:
    async with room.db() as db:
        root = await db.get_one(RoomRequest, request_id)
        kinds = list(
            await db.scalars(
                select(RoomAssignmentRun.turn_kind)
                .where(RoomAssignmentRun.request_id == request_id)
                .order_by(RoomAssignmentRun.request_run_number)
            )
        )
        assert root.initial_input_consumed
        assert root.run_count == len(kinds)
        return kinds, root.auto_run_streak


async def verify_turns(fx: WorkFixture) -> dict:
    room = await fx.sibling_room()
    targets = [room.agent_a, room.agent_b]
    root = await room.admit(await room.approved(agent_ids=targets), targets)
    initial = await attempts(room, root.id)
    assert {row.agent for row in initial} == set(targets)
    await completed(room, root.id, currents={row.id for row in initial})
    assert await _turns(room, root.id) == (["requester", "continuation"], 0)
    [old] = [row for row in initial if row.agent == room.agent_a]
    [other] = [row for row in initial if row.agent == room.agent_b]

    replace = await command(
        room, "requester", old.task, old.id, "reassign", target_agent_id=room.agent_c
    )
    new = await successor(room, root.id, replace.id, old)
    await completed(room, root.id, currents={new.id, other.id})
    recorded = await _turns(room, root.id)
    assert recorded == (["requester", "continuation", "automatic"], 1)

    back = await command(
        room, "requester", old.task, new.id, "reassign", target_agent_id=room.agent_a
    )
    next_attempt = await successor(room, root.id, back.id, new)
    async with asyncio.timeout(60):
        while True:
            [held] = [row for row in await attempts(room, root.id) if row.id == next_attempt.id]
            if held.outcome == "auto_streak":
                break
            assert held.run is None
            await asyncio.sleep(0.25)
    assert held.status == "waiting"
    assert held.run is None
    assert await _turns(room, root.id) == recorded

    # The next original requester message has its own budget, even in the same room.
    fresh = await room.admit(await room.approved(agent_ids=[room.agent_a]), [room.agent_a])
    [independent] = await attempts(room, fresh.id)
    await completed(room, fresh.id, currents={independent.id})
    assert await _turns(room, fresh.id) == (["requester"], 0)
    assert await _turns(room, root.id) == recorded
    return {
        "physical_turn_kinds": recorded[0],
        "automatic_turns_at_limit": recorded[1],
        "next_reassignment_outcome": held.outcome,
        "next_reassignment_physical_runs": 0,
        "fresh_message_automatic_turns": 0,
    }
