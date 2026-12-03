"""A lost multi-target wake is recovered per requester with independent transaction retries."""

from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import UUID

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import SCOPE_INFO_KEY, session_org
from app.feature_settings import ROOM_MAX_CONCURRENT_RUNS, with_feature
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Tenant
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomDelivery
from app.services import room_work_recovery
from app.services.room_work import admit_room_request, dispatch_room_assignment
from app.services.room_work_dispatch_denial import settle_queued_dispatch_denial
from tests.rooms.direct_work_fixture import make_direct_message, make_direct_work


async def test_lost_wake_retries_failed_target_without_starving_or_duplicating_other_receipts(
    room_share_sessions: None, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = await make_direct_work(db, agent_count=3)
    tenant = await db.get_one(Tenant, sample.actor.tenant_id)
    tenant.settings = with_feature(tenant.settings, ROOM_MAX_CONCURRENT_RUNS, "4")
    targets = [agent.id for agent in sample.agents]
    message = await make_direct_message(db, sample.room, sample.period, targets)
    await admit_room_request(
        db,
        sample.actor,
        message_id=message.id,
        agent_ids=targets,
        authz=sample.authz,
    )
    await db.commit()
    first, second, third = await db.scalars(select(RoomAssignment.id).order_by(RoomAssignment.id))
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 0
    await db.commit()

    attempts: list[UUID] = []

    async def dispatch(session: AsyncSession, assignment_id: UUID) -> RoomDelivery:
        assert session.info[SCOPE_INFO_KEY] == {
            "app.tenant_id": str(sample.actor.tenant_id),
            "app.user_id": str(sample.actor.user_id),
        }
        assert session_org(session) == sample.actor.org_id
        attempts.append(assignment_id)
        if attempts == [first]:
            await session.execute(
                update(RoomAssignment).where(RoomAssignment.id == first).values(outcome="partial")
            )
            raise RuntimeError("simulated failure after a transactional write")
        try:
            return await dispatch_room_assignment(session, assignment_id, authz=sample.authz)
        except Exception as error:
            pytest.fail(f"unexpected real dispatch failure for {assignment_id}: {error}")

    monkeypatch.setattr(room_work_recovery, "dispatch_room_assignment", dispatch)
    monkeypatch.setattr(room_work_recovery, "_BATCH_SIZE", 2)
    monkeypatch.setattr(room_work_recovery, "_scan_after", None)
    for expected in ([first, second], [first, second, third], [first, second, third, first]):
        await room_work_recovery.recover_waiting_room_assignments()
        assert attempts == expected
    await room_work_recovery.recover_waiting_room_assignments()
    assert attempts == [first, second, third, first]
    assert await db.scalar(select(RoomAssignment.outcome).where(RoomAssignment.id == first)) is None
    receipts = (
        await db.execute(
            select(RoomDelivery.assignment_id, RoomDelivery.status, RoomDelivery.input_id)
        )
    ).all()
    assert {receipt.assignment_id for receipt in receipts} == {first, second, third}
    assert {receipt.status for receipt in receipts} == {"accepted"}
    assert {receipt.input_id for receipt in receipts} == set(
        await db.scalars(select(ConversationRunInput.id))
    )
    assert len({receipt.input_id for receipt in receipts}) == 3


async def test_permanent_denial_releases_lane_for_next_valid_request(
    room_share_sessions: None, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = await make_direct_work(db, agent_count=2)
    targets = [agent.id for agent in sample.agents]
    bad = await admit_room_request(
        db, sample.actor, message_id=sample.message.id, agent_ids=targets, authz=sample.authz
    )
    await db.commit()
    later = await make_direct_message(db, sample.room, sample.period, targets)
    good = await admit_room_request(
        db, sample.actor, message_id=later.id, agent_ids=targets, authz=sample.authz
    )
    # Make both lanes' FIFO order explicit even on SQLite's seconds-resolution clock.
    await db.execute(
        update(RoomAssignment)
        .where(RoomAssignment.request_id == bad.id)
        .values(queued_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    sample.message.body_digest = "0" * 64
    await db.commit()
    monkeypatch.setattr(room_work_recovery, "_scan_after", None)
    monkeypatch.setattr(
        room_work_recovery,
        "dispatch_room_assignment",
        partial(dispatch_room_assignment, authz=sample.authz),
    )
    monkeypatch.setattr(
        room_work_recovery,
        "settle_queued_dispatch_denial",
        partial(settle_queued_dispatch_denial, authz=sample.authz),
    )
    await room_work_recovery.recover_waiting_room_assignments()
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 0
    failed_receipts = await db.scalars(
        select(RoomDelivery.status).where(RoomDelivery.request_id == bad.id)
    )
    assert list(failed_receipts) == ["failed", "failed"]
    await db.commit()
    await room_work_recovery.recover_waiting_room_assignments()
    accepted = list(
        await db.scalars(select(RoomDelivery.input_id).where(RoomDelivery.request_id == good.id))
    )
    assert len(set(accepted)) == 2
    assert set(accepted) == set(await db.scalars(select(ConversationRunInput.id)))
