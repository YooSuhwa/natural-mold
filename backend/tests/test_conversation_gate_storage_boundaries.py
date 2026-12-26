from __future__ import annotations

from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import admit, admit_input
from app.conversation_gate.policy import GatePolicy, GateScope, current_web_ingress_policy
from app.conversation_runs.inbox import (
    AgentInput,
    InputSender,
    UserMessage,
    admit_inbox_post,
    inbox_gate_value,
    post_to_inbox,
)
from app.conversation_runs.sources import web_input_path
from app.models.conversation import Conversation
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Tenant
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.security.ag_ui_delivery_envelope import DeliveryIdentity, _binding, seal_delivery
from app.services.agent_execution_acceptance import (
    OwnedExecutionRequest,
    _preview_value,
    accept_owned_execution,
)
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent
from tests.sqlite_test_engine import TestSession


async def test_web_rollout_leaves_other_presets_available_and_refuses_false_route(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    cid = await seed_conversation_with_agent()
    ctx = unit_context(TEST_USER_ID)
    post = UserMessage(
        cid, ctx, "request", {"messages": [{"role": "user", "content": "hello"}]}, []
    )
    for path in ("draft", "ui"):
        assert web_input_path(path, "standard") == "web_ingress"
        assert web_input_path(path, "skill_builder") == "other_web_ingress"

    with pytest.raises(GateRejected) as rejected:
        await admit_inbox_post(db, post)
    assert rejected.value.reason == GateReason.STALE_POLICY
    other = replace(post, gate_path="other_web_ingress")
    with pytest.raises(GateRejected) as rejected:
        await admit_inbox_post(db, other)
    assert rejected.value.reason == GateReason.STALE_POLICY
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 0

    conv = await db.get(Conversation, cid)
    assert conv is not None
    conv.source = "settings_test"
    await db.commit()
    receipt = await admit_inbox_post(db, other)
    assert receipt.created
    assert receipt.queued.admission_inspection_status == "not_required"


@pytest.mark.parametrize("enabled", [False, True])
async def test_inbox_rejects_missing_changed_or_retargeted_input(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", enabled)
    marker = "synthetic-private-word"
    context = OrgContext(uuid4(), uuid4(), uuid4())
    post = UserMessage(uuid4(), context, "test-receipt", {"text": "accepted"}, [])
    scope, value = inbox_gate_value(post)
    if enabled:
        _, proof = await admit(GatePolicy(context.tenant_id, "off"), scope, value)
    else:
        _, proof = await admit_input(GatePolicy(context.tenant_id, "off"), scope, value)
    for attempt, token in (
        (post, None),
        (replace(post, input_payload={"text": marker}), proof),
        (replace(post, conversation_id=uuid4()), proof),
        (replace(post, context=replace(context, tenant_id=uuid4())), proof),
        (replace(post, attachment_ids=[uuid4()]), proof),
        (replace(post, client_request_id=marker), proof),
    ):
        with pytest.raises(GateRejected) as rejected:
            await post_to_inbox(db, attempt, admitted=token, policy_version=proof.policy_version)
        assert rejected.value.reason == GateReason.INVALID_ADMISSION
        assert marker not in str(rejected.value)
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 0


async def test_checked_text_pin_belongs_to_the_first_queue_write(db: AsyncSession) -> None:
    ctx = unit_context(TEST_USER_ID)
    message_id = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    text = "contact me at synthetic@example.com"
    post = UserMessage(
        await seed_conversation_with_agent(),
        ctx,
        "receipt",
        {"messages": [{"role": "user", "id": str(message_id), "content": text}]},
        [],
        input_id=message_id,
    )
    current = GatePolicy(ctx.tenant_id, mode="enforce")
    scope, body = inbox_gate_value(post)
    protected, proof = await admit(current, scope, body)
    payload = protected["input_payload"]
    assert isinstance(payload, dict) and text not in str(payload)
    with pytest.raises(GateRejected):
        await post_to_inbox(db, post, admitted=proof, policy_version=current.version)
    safe = replace(post, input_payload=payload)
    stored = await post_to_inbox(db, safe, admitted=proof, policy_version=current.version)
    assert stored.created and stored.queued.input_payload == payload
    assert stored.queued.admission_policy_version == current.version
    assert stored.queued.admission_inspection_status == "complete"

    later = replace(current, tenant_etag="later-version")
    _, second = await admit(later, *inbox_gate_value(safe))
    retry = await post_to_inbox(db, safe, admitted=second, policy_version=later.version)
    assert not retry.created and retry.queued.id == stored.queued.id
    assert retry.queued.admission_policy_version == current.version


async def test_published_inbox_rejects_proof_for_a_weaker_policy(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    cid = await seed_conversation_with_agent()
    context = unit_context(TEST_USER_ID)
    tenant = await db.get(Tenant, context.tenant_id)
    assert tenant is not None
    tenant.settings = {
        **(tenant.settings or {}),
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce").model_dump(mode="json"),
        WEB_PUBLISHED_KEY: True,
    }
    await db.commit()
    async with TestSession() as preflight:
        current = await current_web_ingress_policy(preflight, context.tenant_id)
    snapshot = current.to_snapshot()
    assert "_read_mac" not in snapshot
    historical = GatePolicy.from_snapshot(context.tenant_id, snapshot)
    post = UserMessage(
        cid,
        context,
        "request",
        {"messages": [{"role": "user", "id": "public", "content": "hi"}]},
        [],
    )
    for weaker in (replace(current, mode="off"), replace(current, mode="observe"), historical):
        _, proof = await admit(weaker, *inbox_gate_value(post))
        with pytest.raises(GateRejected) as rejected:
            await post_to_inbox(db, post, admitted=proof, policy_version=weaker.version)
        assert rejected.value.reason == GateReason.STALE_POLICY
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 0

    _, proof = await admit(current, *inbox_gate_value(post))
    assert (await post_to_inbox(db, post, admitted=proof, policy_version=current.version)).created
    await db.commit()
    tenant.settings = {**tenant.settings, WEB_PUBLISHED_KEY: False}
    await db.commit()
    stale = replace(post, client_request_id="next-request")
    _, stale_proof = await admit(current, *inbox_gate_value(stale))
    with pytest.raises(GateRejected) as rejected:
        await post_to_inbox(db, stale, admitted=stale_proof, policy_version=current.version)
    assert rejected.value.reason == GateReason.STALE_POLICY
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 1


async def test_agent_sender_and_label_are_part_of_the_approved_value(db: AsyncSession) -> None:
    post = AgentInput(
        uuid4(),
        OrgContext(uuid4(), uuid4(), uuid4()),
        "conversation_message",
        "approved",
        "delivery",
        InputSender(conversation_id=uuid4()),
        {"from-title": "old"},
    )
    _, proof = await admit_input(GatePolicy(post.context.tenant_id, "off"), *inbox_gate_value(post))
    for changed in (
        replace(post, details={"from-title": "changed"}),
        replace(post, sender=InputSender(conversation_id=uuid4())),
    ):
        with pytest.raises(GateRejected) as rejected:
            await post_to_inbox(db, changed, admitted=proof)
        assert rejected.value.reason == GateReason.INVALID_ADMISSION


async def test_private_seal_refuses_unchecked_body_or_different_command(db: AsyncSession) -> None:
    context = OrgContext(uuid4(), uuid4(), uuid4())
    identity = DeliveryIdentity(
        context.tenant_id,
        context.org_id,
        context.user_id,
        uuid4(),
        "public",
        uuid4(),
        "edit",
        None,
        "checkpoint",
    )
    scope = GateScope.from_context(
        context, identity.conversation_id, "delivery", identity.source, path=identity.purpose
    )
    _, proof = await admit_input(
        GatePolicy(context.tenant_id, "off"),
        scope,
        {"binding": _binding(identity), "payload": "accepted"},
    )
    for target, payload, token in (
        (identity, "accepted", None),
        (identity, "changed", proof),
        (replace(identity, public_run_id="other"), "accepted", proof),
        (replace(identity, run_id=uuid4()), "accepted", proof),
        (replace(identity, purpose="other"), "accepted", proof),
    ):
        with pytest.raises(GateRejected) as rejected:
            await seal_delivery(db, target, payload, admitted=token)
        assert rejected.value.reason == GateReason.INVALID_ADMISSION


async def test_chat_preview_requires_approval_bound_to_run_before_db_lock(db: AsyncSession) -> None:
    request = OwnedExecutionRequest(
        uuid4(),
        uuid4(),
        OrgContext(uuid4(), uuid4(), uuid4()),
        "chat",
        "approved",
    )
    scope, value = _preview_value(request)
    _, proof = await admit_input(GatePolicy(scope.tenant_id, "off"), scope, value)
    for attempt, token in (
        (request, None),
        (replace(request, root_agent_id=uuid4()), proof),
        (replace(request, input_preview="changed"), proof),
        (replace(request, run_metadata={"new": "content"}), proof),
    ):
        with pytest.raises(GateRejected) as rejected:
            await accept_owned_execution(db, attempt, admitted=token)
        assert rejected.value.reason == GateReason.INVALID_ADMISSION
        assert not db.in_transaction()
