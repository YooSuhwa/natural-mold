"""Recover a queued dispatch only while the original admission is still invalid."""

from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_gate import room_delivery
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.database import tenant_session
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work import RoomAssignment, RoomMessage
from app.models.room_work_execution import RoomDelivery, RoomExecutionBinding
from app.services.room_work import admit_room_request, dispatch_room_assignment
from app.services.room_work_dispatch_denial import settle_queued_dispatch_denial
from tests.rooms.direct_work_fixture import DirectWork, make_direct_work


async def _queued_target(db: AsyncSession) -> tuple[DirectWork, UUID]:
    work = await make_direct_work(db, agent_count=2)
    agent_ids = [agent.id for agent in work.agents]
    request = await admit_room_request(
        db, work.actor, message_id=work.message.id, agent_ids=agent_ids, authz=work.authz
    )
    target_id = (
        await db.scalars(
            select(RoomAssignment.id).where(
                RoomAssignment.request_id == request.id, RoomAssignment.agent_id == agent_ids[0]
            )
        )
    ).one()
    await db.commit()
    return work, target_id


async def _failed_dispatch(work: DirectWork, target_id: UUID, expected: GateReason) -> GateRejected:
    async with tenant_session(work.actor) as failed:
        with pytest.raises(GateRejected) as error:
            await dispatch_room_assignment(failed, target_id, authz=work.authz)
        assert error.value.reason == expected
        attempt = await failed.get_one(RoomAssignment, target_id)
        assert attempt.status == "running" and attempt.binding_id is not None
        assert await failed.get(RoomExecutionBinding, attempt.binding_id) is not None
        await failed.rollback()
    return error.value


async def _assert_unlaunched(db: AsyncSession, target_id: UUID) -> None:
    attempt = await db.get_one(RoomAssignment, target_id)
    delivery = (
        await db.scalars(select(RoomDelivery).where(RoomDelivery.assignment_id == target_id))
    ).one()
    assert (attempt.status, attempt.wait_reason, attempt.binding_id) == ("queued", "turn", None)
    assert (delivery.status, delivery.input_id, delivery.binding_id) == ("pending", None, None)
    for table in (Conversation, RoomExecutionBinding, ConversationRun, ConversationRunInput):
        assert await db.scalar(select(table.id).limit(1)) is None


@pytest.mark.parametrize("reason", [GateReason.INVALID_ADMISSION, GateReason.STALE_POLICY])
async def test_dispatch_denial_cannot_reject_a_repaired_source(
    room_share_sessions: None, db: AsyncSession, reason: GateReason
) -> None:
    work, target_id = await _queued_target(db)
    version = work.message.policy_version
    digest = work.message.body_digest
    if reason == GateReason.STALE_POLICY:
        work.message.policy_version = "0" * 64
        work.message.body_digest = room_delivery.room_message_digest(work.message)
    else:
        work.message.body_digest = None
    await db.commit()

    error = await _failed_dispatch(work, target_id, reason)
    async with tenant_session(work.actor) as repair:
        await _assert_unlaunched(repair, target_id)
        message = await repair.get_one(RoomMessage, work.message.id)
        message.policy_version, message.body_digest = version, digest
        await repair.commit()
    async with tenant_session(work.actor) as settle:
        assert not await settle_queued_dispatch_denial(
            settle, work.actor, target_id, error, authz=work.authz
        )
        await settle.commit()
    async with tenant_session(work.actor) as retry:
        await _assert_unlaunched(retry, target_id)
        accepted = await dispatch_room_assignment(retry, target_id, authz=work.authz)
        assert accepted.status == "accepted" and accepted.input_id is not None
        await retry.commit()


async def test_detector_outage_after_slot_claim_remains_retryable(
    room_share_sessions: None, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    work, target_id = await _queued_target(db)

    async def unavailable(db: AsyncSession, policy: GatePolicy) -> None:
        raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)

    with monkeypatch.context() as offline:
        offline.setattr(
            "app.conversation_gate.admission_versions.recheck_detector_version", unavailable
        )
        error = await _failed_dispatch(work, target_id, GateReason.DETECTOR_UNAVAILABLE)
        async with tenant_session(work.actor) as settle:
            assert not await settle_queued_dispatch_denial(
                settle, work.actor, target_id, error, authz=work.authz
            )
            await settle.commit()
    async with tenant_session(work.actor) as retry:
        await _assert_unlaunched(retry, target_id)
        accepted = await dispatch_room_assignment(retry, target_id, authz=work.authz)
        assert accepted.status == "accepted" and accepted.input_id is not None
        await retry.commit()
