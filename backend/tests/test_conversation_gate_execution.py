from dataclasses import replace
from functools import partial
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import admit
from app.conversation_gate.policy import GatePolicy
from app.conversation_runs.inbox import UserMessage, inbox_gate_value, post_to_inbox
from app.guardrails.pinning import (
    ADMISSION_METADATA_KEY,
    guardrails_for_takeover,
    pin_run_guardrails,
    run_guardrails,
)
from app.services import conversation_run_queue_worker
from app.services.conversation_run_queue_claim import ClaimedConversationInput, claim_next_input
from app.services.conversation_run_queue_launch import (
    launch_claimed_input,
    launch_claimed_input_here,
)
from tests.authz.run_fixture_config import run_fixture_config
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent


async def _protected_claim(db: AsyncSession) -> tuple[GatePolicy, ClaimedConversationInput]:
    context = unit_context(TEST_USER_ID)
    conversation_id = await seed_conversation_with_agent()
    policy = GatePolicy(context.tenant_id, "enforce", prohibit_original=True)
    post = UserMessage(
        conversation_id,
        context,
        "request-id",
        {"messages": [{"id": "message-id", "role": "user", "content": "hello"}]},
        [],
    )
    _, proof = await admit(policy, *inbox_gate_value(post))
    await post_to_inbox(db, post, admitted=proof, policy_version=policy.version)
    await db.commit()
    claimed = await claim_next_input(db, conversation_id=conversation_id, context=context)
    assert claimed is not None
    assert claimed.run.input_preview is None
    assert claimed.run.metadata_json is not None
    assert claimed.run.metadata_json[ADMISSION_METADATA_KEY] == policy.to_snapshot()
    await db.commit()
    return policy, claimed


@pytest.mark.parametrize("worker", [False, True], ids=["api-local", "worker"])
async def test_launch_keeps_admitted_policy_after_rollback(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, worker: bool
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    policy, claimed = await _protected_claim(db)
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    cfg = await run_fixture_config(claimed.run.id, TestSession)
    monkeypatch.setattr(
        conversation_run_queue_worker, "resolve_agent_context", AsyncMock(return_value=cfg)
    )
    start = AsyncMock()
    monkeypatch.setattr(conversation_run_queue_worker, "start_conversation_run", start)
    launch = launch_claimed_input_here if worker else launch_claimed_input
    assert await launch(claimed.input.id) is not None
    start.assert_awaited_once()
    assert start.await_args is not None
    assert start.await_args.kwargs["cfg"].conversation_gate == policy
    assert start.await_args.kwargs["input_payload"] == claimed.input.input_payload


async def test_launch_refuses_a_mismatched_or_missing_run_pin(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, claimed = await _protected_claim(db)
    assert claimed.run.metadata_json is not None
    claimed.run.metadata_json = {
        k: v for k, v in claimed.run.metadata_json.items() if k != ADMISSION_METADATA_KEY
    }
    await db.commit()
    start = AsyncMock()
    monkeypatch.setattr(conversation_run_queue_worker, "start_conversation_run", start)
    await launch_claimed_input_here(claimed.input.id)
    start.assert_not_awaited()
    await db.refresh(claimed.run)
    assert claimed.run.status == "failed"
    assert claimed.run.error_code == GateReason.INVALID_ADMISSION


async def test_materialization_and_takeover_verify_the_original_admission(db: AsyncSession) -> None:
    policy, claimed = await _protected_claim(db)
    context = unit_context(TEST_USER_ID)
    read = partial(
        run_guardrails,
        db,
        claimed.run,
        tenant_id=context.tenant_id,
        agent_id=claimed.run.agent_id,
        runtime_profile="standard",
    )
    with pytest.raises(GateRejected):
        await read()
    pinned = await pin_run_guardrails(
        db,
        run_id=claimed.run.id,
        conversation_id=claimed.run.conversation_id,
        context=context,
        agent_id=claimed.run.agent_id,
        runtime_profile="standard",
        resume=False,
    )
    assert pinned.conversation_gate == policy
    assert (await read()).conversation_gate == policy
    recovered = await guardrails_for_takeover(db, claimed.run, tenant_id=context.tenant_id)
    assert recovered is not None and recovered.conversation_gate == policy
    assert claimed.run.metadata_json is not None
    claimed.run.metadata_json = {
        **claimed.run.metadata_json,
        ADMISSION_METADATA_KEY: replace(policy, action="block").to_snapshot(),
    }
    with pytest.raises(GateRejected):
        await read()
    with pytest.raises(GateRejected):
        await guardrails_for_takeover(db, claimed.run, tenant_id=context.tenant_id)
