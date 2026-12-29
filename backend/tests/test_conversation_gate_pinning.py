from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import admit, admit_input
from app.conversation_gate.policy import GatePolicy, GateScope
from app.guardrails.pinning import (
    PinnedGuardrails,
    admission_policy_for_input,
    guardrails_for_takeover,
    pin_admission_guardrails,
    pin_run_guardrails,
    queue_admission_policy,
)
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput, JsonValue
from app.models.organization import Tenant
from app.schemas.conversation_gate import WEB_PUBLISHED_KEY
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.legacy_chat_fixture import legacy_chat_settings
from tests.test_guardrail_policy import _agent, _new_run, _run


@pytest.mark.usefixtures("unconfigured_company", "automatic_web_protection")
async def test_default_holds_uninspected_chat_until_explicit_opt_out(db: AsyncSession) -> None:
    context = unit_context(TEST_USER_ID)
    agent_id = await _agent(db)
    conversation_id, _ = await _run(db, agent_id)
    queued = ConversationRunInput(
        conversation_id=conversation_id,
        agent_id=agent_id,
        user_id=context.user_id,
        source="chat",
        client_request_id="before-upgrade",
        status="pending",
        position=1,
        input_payload={"messages": [{"role": "user", "content": "old@example.invalid"}]},
    )
    db.add(queued)
    await db.commit()
    with pytest.raises(GateRejected) as denied:
        await queue_admission_policy(db, queued, context, conversation_source="ui")
    assert denied.value.reason == GateReason.ROLLOUT_PAUSED
    assert queued.status == "pending" and "old@example.invalid" not in str(denied.value)

    tenant = await db.get_one(Tenant, context.tenant_id)
    tenant.settings = {**tenant.settings, **legacy_chat_settings()}
    await db.commit()
    assert await queue_admission_policy(db, queued, context, conversation_source="ui") is None


async def test_unpublished_template_does_not_hold_an_old_queue_input(db: AsyncSession) -> None:
    context = unit_context(TEST_USER_ID)
    agent_id = await _agent(db)
    conversation_id, _ = await _run(db, agent_id)
    queued = ConversationRunInput(
        conversation_id=conversation_id,
        agent_id=agent_id,
        user_id=context.user_id,
        source="chat",
        client_request_id="before-publication",
        status="pending",
        position=1,
        input_payload={},
    )
    db.add(queued)
    tenant = await db.get(Tenant, context.tenant_id)
    assert tenant is not None
    tenant.settings = {
        "guardrails": {"mode": "enforced", "default_template": f"company:{uuid4()}"},
        "conversation_gate": {"web_mode": "enforce"},
        WEB_PUBLISHED_KEY: False,
    }
    await db.commit()
    assert await queue_admission_policy(db, queued, context, conversation_source="ui") is None
    tenant.settings = {**tenant.settings, WEB_PUBLISHED_KEY: True}
    await db.commit()
    with pytest.raises(GateRejected) as denied:
        await queue_admission_policy(db, queued, context, conversation_source="ui")
    assert denied.value.reason == GateReason.STALE_POLICY


async def test_input_pin_uses_the_admission_transaction_and_rejects_replacement(
    db: AsyncSession,
) -> None:
    context = unit_context(TEST_USER_ID)
    conversation, _ = await _run(db, await _agent(db))
    scope = GateScope.from_context(context, conversation, "inbox", "chat")
    policy = GatePolicy(context.tenant_id, "off")
    _, proof = await admit_input(policy, scope, {"text": "hello"})
    row = ConversationRunInput(
        conversation_id=conversation,
        user_id=context.user_id,
        source="chat",
        client_request_id="input-pin",
        status="pending",
        position=1,
        input_payload={},
    )
    _, other = await admit_input(policy, replace(scope, user_id=uuid4()), {})
    for invalid in (other, replace(proof, policy_version="0" * 64)):
        with pytest.raises(GateRejected) as rejected:
            pin_admission_guardrails(row, invalid)
        assert rejected.value.reason == GateReason.INVALID_ADMISSION
    db.add(row)
    pin_admission_guardrails(row, proof)
    await db.flush()
    assert row.admission_policy_version == proof.policy_version
    assert row.admission_inspection_status == "not_required"
    assert row.admission_detector_version is None
    assert admission_policy_for_input(row, context) == policy
    with pytest.raises(GateRejected) as repin:
        pin_admission_guardrails(row, proof)
    assert repin.value.reason == GateReason.INVALID_ADMISSION
    input_id = row.id
    await db.rollback()
    assert await db.get(ConversationRunInput, input_id) is None


async def test_input_retains_the_resolved_policy_across_company_change(db: AsyncSession) -> None:
    from app.conversation_gate.policy import read_admission_policy

    context = unit_context(TEST_USER_ID)
    conversation, _ = await _run(db, await _agent(db))
    scope = GateScope.from_context(context, conversation, "inbox", "chat")
    initial = await read_admission_policy(db, context.tenant_id)
    marker = "unique-synthetic-conversation-text"
    body: dict[str, JsonValue] = {"text": marker}
    _, proof = await admit(initial, scope, body)
    row = ConversationRunInput(
        conversation_id=conversation,
        user_id=context.user_id,
        source="chat",
        client_request_id="input-snapshot",
        status="pending",
        position=1,
        input_payload=body,
    )
    db.add(row)
    pin_admission_guardrails(row, proof)
    await db.commit()
    input_id = row.id
    company = await db.get(Tenant, context.tenant_id)
    assert company is not None
    company.settings = {
        **(company.settings or {}),
        "conversation_gate": {
            "web_mode": "enforce",
            "prohibit_original": True,
            "on_detection": "block",
            "required_detector": "common",
        },
    }
    await db.commit()
    assert (await read_admission_policy(db, context.tenant_id)).version != initial.version
    db.expire_all()
    queued = await db.get(ConversationRunInput, input_id)
    assert queued is not None and marker not in str(queued.admission_policy_snapshot)
    assert admission_policy_for_input(queued, context) == initial
    with pytest.raises(GateRejected):
        admission_policy_for_input(queued, replace(context, tenant_id=uuid4()))
    queued.admission_policy_version = "b" * 64
    with pytest.raises(GateRejected):
        admission_policy_for_input(queued, context)


async def test_resume_and_worker_takeover_restore_the_admitted_company_policy(
    db: AsyncSession,
) -> None:
    context = unit_context(TEST_USER_ID)
    agent = await _agent(db)
    conversation, run_id = await _run(db, agent)
    initial = GatePolicy(
        context.tenant_id, mode="enforce", configured_mode="enforce", prohibit_original=True
    )
    changed = replace(initial, action="block")

    async def pin(run_id: UUID, gate: GatePolicy, *, resume: bool) -> PinnedGuardrails:
        return await pin_run_guardrails(
            db,
            run_id=run_id,
            conversation_id=conversation,
            context=context,
            agent_id=agent,
            runtime_profile="standard",
            resume=resume,
            admission_policy=gate,
        )

    with pytest.raises(GateRejected):
        await pin(run_id, replace(initial, tenant_id=uuid4()), resume=False)
    first = await pin(run_id, initial, resume=False)
    assert first.conversation_gate == initial
    resumed_id = await _new_run(db, conversation, agent)
    resumed = await pin(resumed_id, changed, resume=True)
    assert resumed.conversation_gate == initial
    db.expire_all()
    row = await db.get(ConversationRun, resumed_id)
    assert row is not None
    restored = await guardrails_for_takeover(db, row, tenant_id=context.tenant_id)
    assert restored is not None and restored.conversation_gate == initial
    fresh = await pin(await _new_run(db, conversation, agent), changed, resume=False)
    assert fresh.conversation_gate == changed


async def test_resume_does_not_inherit_a_newer_sibling_turns_admission(db: AsyncSession) -> None:
    context = unit_context(TEST_USER_ID)
    agent = await _agent(db)
    conversation, unprotected_parent = await _run(db, agent)
    sibling = await _new_run(db, conversation, agent)
    protected = GatePolicy(context.tenant_id, mode="enforce", configured_mode="enforce")
    await pin_run_guardrails(
        db,
        run_id=sibling,
        conversation_id=conversation,
        context=context,
        agent_id=agent,
        runtime_profile="standard",
        resume=False,
        admission_policy=protected,
    )
    resume_id = await _new_run(db, conversation, agent)
    run = await db.get(ConversationRun, resume_id)
    assert run is not None
    run.parent_run_id = unprotected_parent
    await db.commit()
    restored = await pin_run_guardrails(
        db,
        run_id=resume_id,
        conversation_id=conversation,
        context=context,
        agent_id=agent,
        runtime_profile="standard",
        resume=True,
    )
    assert restored.conversation_gate is None
