"""A room inbox receipt must survive restart without changing its value or its authority."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import room_context_for_input
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import admit_unenforced
from app.conversation_gate.policy import GatePolicy, GateScope
from app.conversation_gate.room_delivery import (
    require_admitted_room_message,
    room_message_digest,
    verify_room_input,
)
from app.conversation_runs.inbox import RoomAssignmentInput, post_to_inbox
from app.exceptions import AppError
from app.guardrails.detectors import Finding
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Tenant
from app.models.room import RoomMemberPeriod
from app.models.room_work_execution import RoomDelivery
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services.room_work import admit_room_request, dispatch_room_assignment
from tests.rooms.direct_work_fixture import DirectWork, make_direct_message, make_direct_work
from tests.sqlite_test_engine import TestSession


async def _deliver(db: AsyncSession, scene: DirectWork) -> UUID:
    await bind_request_authz(scene.authz)
    await admit_room_request(
        db,
        scene.actor,
        message_id=scene.message.id,
        agent_ids=[agent.id for agent in scene.agents],
        authz=scene.authz,
    )
    input_id = await db.scalar(
        select(RoomDelivery.input_id).where(RoomDelivery.room_id == scene.room.id)
    )
    assert input_id is not None
    await db.commit()
    return input_id


async def _recover(db: AsyncSession, scene: DirectWork, input_id: UUID) -> GatePolicy:
    execution = await room_context_for_input(db, input_id, authz=scene.authz)
    row = await db.get(ConversationRunInput, input_id)
    assert row is not None
    return await verify_room_input(db, execution, row)


async def test_room_receipt_reconstructs_the_exact_value_in_a_fresh_worker_session(
    db: AsyncSession,
) -> None:
    scene = await make_direct_work(db)
    input_id = await _deliver(db, scene)
    async with TestSession() as worker:
        execution = await room_context_for_input(worker, input_id, authz=scene.authz)
        row = await worker.get(ConversationRunInput, input_id)
        assert row is not None
        policy = await verify_room_input(worker, execution, row)
        assert policy.version == scene.message.policy_version
        assert row.input_payload == {
            "messages": [{"role": "user", "content": scene.message.body, "id": str(row.id)}]
        }


async def test_web_proof_cannot_authorize_a_room_assignment_receipt(db: AsyncSession) -> None:
    scene = await make_direct_work(db)
    input_id = await _deliver(db, scene)
    execution = await room_context_for_input(db, input_id, authz=scene.authz)
    delivery = await db.scalar(select(RoomDelivery).where(RoomDelivery.input_id == input_id))
    assert delivery is not None
    scope = GateScope.from_context(scene.actor, execution.conversation_id, "inbox", "chat")
    proof = admit_unenforced(scope, {})
    with pytest.raises(GateRejected) as refused:
        await post_to_inbox(db, RoomAssignmentInput(execution, delivery.id), admitted=proof)
    assert refused.value.reason is GateReason.INVALID_ADMISSION
    # An ordinary org member has valid IDs but possesses no assignment execution authority.
    unissued = RoomAssignmentInput(cast(RoomExecutionContext, scene.actor), delivery.id)
    with pytest.raises(GateRejected) as unbound:
        await post_to_inbox(db, unissued)
    assert unbound.value.reason is GateReason.INVALID_ADMISSION
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 1


async def test_two_targets_of_the_same_message_cannot_exchange_receipts(db: AsyncSession) -> None:
    scene = await make_direct_work(db, agent_count=2)
    await bind_request_authz(scene.authz)
    request = await admit_room_request(
        db,
        scene.actor,
        message_id=scene.message.id,
        agent_ids=[agent.id for agent in scene.agents],
        authz=scene.authz,
    )
    assignments = list(
        await db.scalars(
            select(RoomDelivery.assignment_id).where(RoomDelivery.request_id == request.id)
        )
    )
    assert len(assignments) == 2
    await db.commit()
    inputs = []
    for assignment_id in assignments:
        delivery = await dispatch_room_assignment(db, assignment_id, authz=scene.authz)
        assert delivery.input_id is not None
        inputs.append(delivery.input_id)
        await db.commit()
    async with TestSession() as worker:
        execution = await room_context_for_input(worker, inputs[0], authz=scene.authz)
        second = await worker.get_one(ConversationRunInput, inputs[1])
        assert second.agent_id != execution.agent_id
        assert second.conversation_id != execution.conversation_id
        with pytest.raises(AppError):
            await verify_room_input(worker, execution, second)


@pytest.mark.parametrize(
    "dimension",
    [
        "input_payload",
        "attachment_ids",
        "source",
        "sender_conversation_id",
        "sender_task_id",
        "client_request_id",
        "checkpoint_id",
    ],
)
async def test_worker_rejects_drift_in_committed_room_input(
    db: AsyncSession, dimension: str
) -> None:
    scene = await make_direct_work(db)
    input_id = await _deliver(db, scene)
    row = await db.get(ConversationRunInput, input_id)
    assert row is not None
    replacement = {
        "input_payload": {
            "messages": [{"role": "user", "id": str(input_id), "content": "changed"}]
        },
        "attachment_ids": [str(uuid4())],
        "source": "system",
        "sender_conversation_id": uuid4(),
        "sender_task_id": uuid4(),
        "client_request_id": str(uuid4()),
        "checkpoint_id": str(uuid4()),
    }
    setattr(row, dimension, replacement[dimension])
    await db.commit()
    async with TestSession() as worker:
        with pytest.raises(AppError):
            await _recover(worker, scene, input_id)


async def test_worker_rechecks_current_gate_revision_before_using_an_old_room_receipt(
    db: AsyncSession,
) -> None:
    scene = await make_direct_work(db)
    input_id = await _deliver(db, scene)
    tenant = await db.get(Tenant, scene.actor.tenant_id)
    assert tenant is not None
    tenant.updated_at = tenant.updated_at + timedelta(seconds=1)
    await db.commit()
    async with TestSession() as worker:
        execution = await room_context_for_input(worker, input_id, authz=scene.authz)
        persisted = await worker.get(ConversationRunInput, input_id)
        assert persisted is not None
        with pytest.raises(GateRejected) as refused:
            await verify_room_input(worker, execution, persisted)
        assert refused.value.reason is GateReason.STALE_POLICY


async def test_room_worker_rejects_an_input_with_only_legacy_admission_fields(
    db: AsyncSession,
) -> None:
    scene = await make_direct_work(db)
    input_id = await _deliver(db, scene)
    row = await db.get_one(ConversationRunInput, input_id)
    row.admission_policy_version = None
    row.admission_policy_snapshot = None
    row.admission_inspection_status = None
    row.admission_detector_version = None
    await db.commit()
    async with TestSession() as worker:
        with pytest.raises(GateRejected) as refused:
            await _recover(worker, scene, input_id)
        assert refused.value.reason is GateReason.INVALID_ADMISSION


async def test_request_gate_binds_original_claimant_targets_and_membership_period(
    db: AsyncSession,
) -> None:
    scene = await make_direct_work(db)
    targets = [agent.id for agent in scene.agents]
    for actor, agent_ids in (
        (replace(scene.actor, user_id=uuid4()), targets),
        (replace(scene.actor, org_id=uuid4()), targets),
        (replace(scene.actor, tenant_id=uuid4()), targets),
        (scene.actor, [uuid4()]),
        (scene.actor, []),
    ):
        with pytest.raises(AppError):
            await require_admitted_room_message(db, scene.message, actor=actor, agent_ids=agent_ids)
    now = datetime.now(UTC)
    scene.period.ended_at = now
    await db.flush()
    db.add(
        RoomMemberPeriod(
            tenant_id=scene.actor.tenant_id,
            org_id=scene.actor.org_id,
            room_id=scene.room.id,
            user_id=scene.actor.user_id,
            joined_at=now,
            confirmed_sources=scene.period.confirmed_sources,
        )
    )
    await db.flush()
    with pytest.raises(AppError):
        await require_admitted_room_message(db, scene.message, actor=scene.actor, agent_ids=targets)


@pytest.mark.parametrize(
    "field", ["thread_id", "client_request_id", "body_digest", "detector_version"]
)
async def test_durable_message_cannot_reuse_a_receipt_after_one_field_changes(
    db: AsyncSession, field: str
) -> None:
    scene = await make_direct_work(db)
    changed = {
        "thread_id": uuid4(),
        "client_request_id": str(uuid4()),
        "body_digest": "0" * 64,
        "detector_version": "other-detector",
    }
    setattr(scene.message, field, changed[field])
    await db.flush()
    with pytest.raises(GateRejected):
        await require_admitted_room_message(
            db, scene.message, actor=scene.actor, agent_ids=[agent.id for agent in scene.agents]
        )


async def _enforced_room(db: AsyncSession) -> DirectWork:
    scene = await make_direct_work(db)
    tenant = await db.get_one(Tenant, scene.actor.tenant_id)
    tenant.settings = {
        **tenant.settings,
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce").model_dump(mode="json"),
        WEB_PUBLISHED_KEY: True,
    }
    await db.commit()
    message = await make_direct_message(db, scene.room, scene.period, [scene.agents[0].id])
    return replace(scene, message=message)


async def test_enforced_company_pins_real_inspection_before_delivery(db: AsyncSession) -> None:
    scene = await _enforced_room(db)
    input_id = await _deliver(db, scene)
    async with TestSession() as worker:
        row = await worker.get_one(ConversationRunInput, input_id)
        policy = await _recover(worker, scene, row.id)
        assert policy.mode == "enforce"
        assert row.admission_inspection_status == "complete"
        assert row.admission_detector_version == policy.detector_version


@pytest.mark.parametrize("unavailable", [False, True], ids=["redaction-needed", "unavailable"])
async def test_enforced_company_refuses_delivery_if_detector_cannot_confirm_the_stored_body(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, unavailable: bool
) -> None:
    scene = await _enforced_room(db)
    detector = (
        Mock(side_effect=RuntimeError("unavailable"))
        if unavailable
        else Mock(return_value=[Finding("EMAIL", 0, 5, 1.0, "common")])
    )
    monkeypatch.setattr("app.conversation_gate.ingress.detect", detector)
    with pytest.raises(GateRejected) as refused:
        await _deliver(db, scene)
    reason = GateReason.DETECTOR_UNAVAILABLE if unavailable else GateReason.INVALID_ADMISSION
    assert refused.value.reason is reason
    detector.assert_called_once()
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 0
    assert await db.scalar(select(func.count()).select_from(RoomDelivery)) == 0


async def test_rehashed_arbitrary_text_cannot_become_a_synthetic_room_receipt(
    db: AsyncSession,
) -> None:
    scene = await make_direct_work(db)
    scene.message.body = "Someone entered this later"
    scene.message.body_digest = room_message_digest(scene.message)
    await db.flush()
    with pytest.raises(GateRejected) as refused:
        await require_admitted_room_message(
            db, scene.message, actor=scene.actor, agent_ids=[scene.agents[0].id]
        )
    assert refused.value.reason is GateReason.INVALID_ADMISSION
