"""The Room sink and a freshly constructed worker resolve the same scoped, safe input."""

from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.organization_execution_gateway import lock_room_command
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_message_source import read_execution_text
from app.conversation_gate.room_text import (
    RoomTextScope,
    admitted_room_text,
    admitted_room_text_digest,
    bind_room_message,
    inspect_room_text,
    read_room_publication_policy,
    read_room_text_policy,
)
from app.models.organization import Tenant
from app.models.room_journal import RoomCommandReceipt, RoomMessageVersion
from app.models.room_work import RoomAssignment, RoomMessage
from app.models.room_work_execution import RoomDelivery
from app.schemas.conversation_gate import (
    SETTINGS_KEY,
    WEB_PUBLISHED_KEY,
    ConversationGateConfig,
    GateMode,
)
from app.services.room_work import admit_room_request, dispatch_room_assignment
from app.services.tenants.versioning import bump_timestamp
from tests.rooms.direct_work_fixture import DirectWork, make_direct_work


def _scope(scene: DirectWork) -> RoomTextScope:
    return RoomTextScope(
        tenant_id=scene.actor.tenant_id,
        org_id=scene.actor.org_id,
        room_id=scene.room.id,
        actor_user_id=scene.actor.user_id,
        member_period_id=scene.period.id,
        command_id=uuid4(),
        command_digest="a" * 64,
        operation="post",
        target_id=uuid4(),
        target_version=1,
        audience="room",
        thread_id=uuid4(),
        target_agent_ids=tuple(sorted(agent.id for agent in scene.agents)),
    )


async def _policy(db: AsyncSession, scene: DirectWork, mode: GateMode) -> GatePolicy:
    tenant = await db.get_one(Tenant, scene.actor.tenant_id)
    tenant.settings = {
        **tenant.settings,
        WEB_PUBLISHED_KEY: mode != "off",
        SETTINGS_KEY: ConversationGateConfig(
            web_mode=mode, prohibit_original=mode == "enforce"
        ).model_dump(mode="json"),
    }
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.commit()
    return await read_room_text_policy(db, scene.actor.tenant_id)


@pytest.mark.usefixtures("unconfigured_company")
@pytest.mark.parametrize("mode", ["off", "observe", "enforce", None])
async def test_room_admits_only_its_sealed_field_and_rehydrates_the_original_version(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, mode: GateMode | None
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    scene = await make_direct_work(db, agent_count=2)
    await bind_request_authz(scene.authz)
    scope = _scope(scene)
    if mode is None:
        tenant = await db.get_one(Tenant, scene.actor.tenant_id)
        assert SETTINGS_KEY not in tenant.settings and WEB_PUBLISHED_KEY not in tenant.settings
        policy = await read_room_text_policy(db, scene.actor.tenant_id)
        assert policy.mode == "enforce" and policy.prohibit_original
        mode = "enforce"
    else:
        policy = await _policy(db, scene, mode)
    raw = "Please reply to fixture.user@example.invalid"
    proof = await inspect_room_text(scope, policy, raw)
    assert (raw == proof.text) == (mode != "enforce")
    assert (dict(proof.observed_counts).get("EMAIL") == 1) == (mode == "observe")
    assert raw not in repr(proof)
    await lock_room_command(db, scene.actor, scene.room.id)
    assert await admitted_room_text(db, scope, proof) == proof.text
    for changed in (
        replace(scope, command_id=uuid4()),
        replace(scope, command_digest="d" * 64),
        replace(scope, member_period_id=uuid4()),
        replace(scope, audience="requester"),
        replace(scope, operation="edit"),
        replace(scope, target_version=2),
        replace(scope, target_id=uuid4()),
        replace(scope, thread_id=uuid4()),
        replace(scope, mentioned_user_ids=(uuid4(),)),
        replace(scope, reply_to_result_id=uuid4()),
        replace(scope, target_agent_ids=()),
        replace(scope, actor_user_id=uuid4()),
        replace(scope, room_id=uuid4()),
    ):
        with pytest.raises(GateRejected):
            await admitted_room_text(db, changed, proof)
    with pytest.raises(GateRejected):
        admitted_room_text_digest(scope, replace(proof, text="substitute"))
    message = RoomMessage(
        id=scope.target_id,
        tenant_id=scope.tenant_id,
        org_id=scope.org_id,
        room_id=scope.room_id,
        member_period_id=scope.member_period_id,
        author_user_id=scope.actor_user_id,
        thread_id=scope.thread_id,
        body=proof.text,
        client_request_id=str(scope.command_id),
        target_agent_ids=[str(agent) for agent in scope.target_agent_ids],
    )
    bind_room_message(message, scope, proof)
    receipt = RoomCommandReceipt(
        id=uuid4(),
        tenant_id=scope.tenant_id,
        org_id=scope.org_id,
        room_id=scope.room_id,
        member_period_id=scope.member_period_id,
        actor_user_id=scope.actor_user_id,
        command_id=scope.command_id,
        operation="room_post",
        request_digest=scope.command_digest,
        digest_version="tenant-hmac-v1:fixture",
    )
    db.add_all([receipt, message])
    await db.flush()
    rev = RoomMessageVersion(
        id=uuid4(),
        tenant_id=scope.tenant_id,
        org_id=scope.org_id,
        room_id=scope.room_id,
        receipt_id=receipt.id,
        message_id=message.id,
        version=1,
        state="posted",
        body=proof.text,
        body_digest=message.body_digest,
        detector_version=message.detector_version,
        policy_semantic_digest=message.policy_semantic_digest,
        policy_version=message.policy_version,
        target_agent_ids=message.target_agent_ids,
    )
    db.add(rev)
    await db.flush()
    message.current_version = 1
    await db.commit()
    assert (await read_execution_text(db, message, 1)).body == proof.text
    request = await admit_room_request(
        db,
        scene.actor,
        message_id=message.id,
        agent_ids=tuple(reversed(scope.target_agent_ids)),
        authz=scene.authz,
    )
    attempts = (
        await db.scalars(select(RoomAssignment).where(RoomAssignment.request_id == request.id))
    ).all()
    assert {attempt.agent_id for attempt in attempts} == set(scope.target_agent_ids)
    await db.commit()
    for attempt in attempts:
        delivery = await dispatch_room_assignment(db, attempt.id, authz=scene.authz)
        assert (
            isinstance(delivery, RoomDelivery)
            and delivery.input_id
            and delivery.status == "accepted"
        )
        await db.commit()
    message.body = "a later edit"
    await db.flush()
    assert (await read_execution_text(db, message, 1)).body == proof.text
    receipt.request_digest = "c" * 64
    await db.flush()
    with pytest.raises(GateRejected):
        await read_execution_text(db, message, 1)


async def test_room_policy_edit_before_lock_rejects_and_install_rollback_preserves_reads(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    scene = await make_direct_work(db)
    await bind_request_authz(scene.authz)
    scope = _scope(scene)
    original = await _policy(db, scene, "observe")
    proof = await inspect_room_text(scope, original, "fixture@example.invalid")
    latest = await _policy(db, scene, "enforce")
    await lock_room_command(db, scene.actor, scene.room.id)
    with pytest.raises(GateRejected) as changed:
        await admitted_room_text(db, scope, proof)
    assert changed.value.reason == GateReason.STALE_POLICY
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", False)
    with pytest.raises(GateRejected) as stopped:
        await read_room_text_policy(db, scene.actor.tenant_id)
    assert stopped.value.reason == GateReason.ROLLOUT_PAUSED
    assert (await read_room_publication_policy(db, scene.actor.tenant_id)).version == latest.version
    assert latest.path_status("room_output", required_detector_ready=True) == "not_applied"
    with pytest.raises(GateRejected):
        await inspect_room_text(scope, latest, "fixture@example.invalid")
