"""A current room reader cannot use a prior membership period's execution."""

from typing import Literal
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.membership_sync import capture_user
from app.authz.room_execution_scope import room_context_for_input
from app.models.conversation_run import ConversationRun
from app.models.organization import OrganizationMember
from app.models.room import RoomMemberPeriod
from app.services import conversation_run_queue_launch as queue
from tests.authz.g03_support import seed_conversation
from tests.authz.queue_resource_fixture import queue_resource_sql
from tests.conftest import TestSession
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution


async def _leave_and_rejoin(rows: ExecutionRows) -> None:
    # Use the same before/after directory projection as membership mutations. No
    # room read or worker runs between the two commits to discover the gap.
    for status in ("suspended", "active"):
        async with TestSession() as directory:
            actor = rows.actor
            member = await directory.get(OrganizationMember, (actor.org_id, actor.user_id))
            assert member is not None
            change = await capture_user(directory, actor.tenant_id, actor.user_id, actor.org_id)
            member.status = status
            await change.queue(directory)
            await directory.commit()


@pytest.mark.parametrize("entry", ["api_queue", "leased_worker", "approval"])
async def test_membership_rejoin_keeps_prior_room_work_closed(
    db: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    entry: Literal["api_queue", "leased_worker", "approval"],
) -> None:
    rows = await seed_unit_room_execution(db, waiting_approval=entry == "approval")
    if entry != "approval":
        # The API has committed its claim but neither execution site has started it.
        rows.run.status = "queued"
    personal = await seed_conversation(db)
    await db.commit()
    if entry == "approval":
        assert rows.approval is not None
        before = await client.get("/api/approvals", params={"status": "pending"})
        assert before.status_code == 200
        assert [item["id"] for item in before.json()["items"]] == [str(rows.approval.id)]
    else:
        async with TestSession() as dispatcher:
            accepted = await room_context_for_input(dispatcher, rows.input.id)
            assert (accepted.member_period_id, accepted.run_id) == (rows.period.id, rows.run.id)

    await _leave_and_rejoin(rows)
    current_period = await db.scalar(
        select(RoomMemberPeriod.id).where(
            RoomMemberPeriod.room_id == rows.room.id,
            RoomMemberPeriod.user_id == rows.actor.user_id,
            RoomMemberPeriod.ended_at.is_(None),
        )
    )
    assert current_period is not None and current_period != rows.request.member_period_id
    room = await client.get(f"/api/rooms/{rows.room.id}")
    assert room.status_code == 200 and room.json()["id"] == str(rows.room.id)

    if entry == "approval":
        assert rows.approval is not None
        pending = await client.get("/api/approvals", params={"status": "pending"})
        assert pending.status_code == 200 and pending.json()["items"] == []
        response = await client.post(
            f"/api/approvals/{rows.approval.id}/decision",
            json={"decisions": [{"type": "reject"}]},
        )
        assert response.status_code == 404
        await db.refresh(rows.approval)
        assert rows.approval.resumed_run_id is None and not rows.approval.decisions
    else:
        start = AsyncMock()
        monkeypatch.setattr(
            "app.services.conversation_run_queue_worker.start_conversation_run", start
        )
        with queue_resource_sql(db) as statements:
            if entry == "api_queue":
                await queue.launch_claimed_input(rows.input.id)
            else:
                await queue.launch_claimed_input_here(rows.input.id, expected_run_id=rows.run.id)
        start.assert_not_awaited()
        assert statements
        assert not any(
            "conversation_run_inputs.input_payload" in statement.lower()
            for statement in statements
            if statement.lstrip().lower().startswith("select")
        )
        await db.refresh(rows.input)
        await db.refresh(rows.run)
        assert rows.input.status == "failed"
        assert (rows.run.status, rows.run.is_active) == ("failed", False)

    room_runs = await db.scalars(
        select(ConversationRun.id).where(ConversationRun.conversation_id == rows.conversation.id)
    )
    assert list(room_runs) == [rows.run.id]
    ordinary = await client.get(f"/api/conversations/{personal.id}")
    assert ordinary.status_code == 200 and ordinary.json()["id"] == str(personal.id)
