"""Cross-service regression tests for the v1 rollout."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.agent_runtime.runtime_config import AgentConfig
from app.models.conversation import Conversation
from app.models.execution_contract import Attempt, Effect, ExecutionRequest
from app.models.spend_event import SpendEvent
from app.services.conversation_run_state import transition_run
from app.services.execution_contract.budget import Lifetime, Quote, reserve
from app.services.execution_contract.effects import plan_effect
from app.services.execution_contract.identity import ContractError
from tests.authz.unit_scope_fixture import unit_context
from tests.execution_contract.test_budget import intent
from tests.execution_contract.test_effects import owned


async def test_delete_protects_pending_evidence_before_cleanup(db, monkeypatch):
    from app.services.chat.conversations import delete_conversation

    checkpoint = AsyncMock()
    offloads = Mock()
    monkeypatch.setattr("app.agent_runtime.checkpointer.delete_thread", checkpoint)
    monkeypatch.setattr("app.agent_runtime.offload_storage.delete_conversation_offloads", offloads)
    run, actor, fence = await owned(db)
    conv = await db.get_one(Conversation, run.conversation_id)
    effect = await plan_effect(db, actor, intent())
    effect.state = "unknown"
    await transition_run(db, run, "failed")
    await db.commit()
    with pytest.raises(HTTPException) as blocked:
        await delete_conversation(db, conv, fence.tenant)
    assert blocked.value.status_code == 409
    checkpoint.assert_not_awaited()
    offloads.assert_not_called()
    effect.state = "canceled"
    await db.commit()
    await delete_conversation(db, conv, fence.tenant)
    await db.commit()
    req = await db.get_one(ExecutionRequest, actor.request_id)
    assert req.conversation_id is None and req.root_run_id is None
    assert actor.retired_run_id and not actor.run_id
    checkpoint.assert_awaited_once()


async def test_retention_detaches_settled_runs_only_after_deadline(db):
    from app.services.retention.conversations import delete_conversation_row

    run, actor, _ = await owned(db)
    cid = run.conversation_id
    await transition_run(db, run, "completed")
    await db.commit()
    match = select(Conversation.id)
    assert not await delete_conversation_row(db, cid, match)
    row = await db.get_one(ExecutionRequest, actor.request_id)
    row.deadline = datetime.now(UTC) - timedelta(days=1)
    await db.commit()
    assert await delete_conversation_row(db, cid, match)
    await db.commit()
    assert not row.root_run_id and not row.conversation_id


@pytest.mark.parametrize("prepared", [False, True])
async def test_model_callback_links_original_spend_once(db, prepared):
    from langchain_core.outputs import LLMResult

    from app.agent_runtime.run_metrics import RunMetricsAccumulator
    from app.agent_runtime.spend_callback import PreparedUsage, SpendCallback
    from app.services.conversation_run_metrics_service import persist_run_metrics_and_usage

    run, actor, token = await owned(db)
    metrics = RunMetricsAccumulator(started_at=None)
    preserve = AsyncMock()
    sink = PreparedUsage(preserve) if prepared else {}
    cfg = AgentConfig(
        "test",
        "mock",
        None,
        None,
        "",
        [],
        str(run.conversation_id),
        org_context=token.tenant,
        cost_per_input_token=1.0,
        cost_per_output_token=2.0,
    )
    callback = SpendCallback(cfg, sink, metrics)
    response = LLMResult(
        generations=[], llm_output={"token_usage": {"prompt_tokens": 5, "completion_tokens": 10}}
    )
    trace = uuid4()
    await callback.on_llm_end(response, run_id=trace)
    (charge,) = sink["_model_charges"].values()
    if prepared:
        preserve.assert_awaited_once_with(charge)
    snapshot = metrics.finalize("completed")
    for _ in range(2):
        await persist_run_metrics_and_usage(db, run=run, snapshot=snapshot, model_name="test")
        await db.commit()
    assert (await db.scalars(select(SpendEvent.event_id))).all() == [charge.event_id]
    attempt = (await db.scalars(select(Attempt))).one()
    assert (
        attempt.spend_event_id == charge.event_id and attempt.participant_id == actor.participant_id
    )
    assert attempt.run_id == run.id and attempt.owner_generation == run.owner_generation
    assert (await db.scalars(select(Effect.state))).all() == ["completed"]


@pytest.mark.parametrize("change", ["expires", "scope"])
async def test_quote_replay_cannot_silently_change_terms(db, change):
    _, actor, _ = await owned(db)
    row = await plan_effect(db, actor, intent())
    now = datetime.now(UTC)
    expiry = now + timedelta(hours=1)
    quote = Quote(Decimal(50), "v1", "test", expires=expiry)
    await reserve(db, row, quote)
    await db.commit()
    scopes = (Lifetime("bundle", uuid4(), now, Decimal(20)),) if change == "scope" else ()
    replay = quote if scopes else Quote(Decimal(50), "v1", "test", expires=now)
    with pytest.raises(ContractError, match="stale|expired"):
        await reserve(db, row, replay, scopes)


async def test_user_only_receipt_keeps_attribution(db):
    from app.services.spend_flush import write_daily_spend
    from app.services.spend_writer import SpendEntry

    _, actor, _ = await owned(db)
    entry = SpendEntry(
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        user_id=actor.caller_user_id,
        agent_id=None,
        model_id=None,
        date=datetime.now(UTC).date(),
        event_id=uuid4(),
        cost_usd=Decimal("0.25"),
        tokens_in=1,
        tokens_out=2,
    )
    await write_daily_spend(db, [entry])
    receipt = await db.get_one(SpendEvent, (actor.tenant_id, entry.event_id))
    assert receipt.agent_id is None and receipt.user_id == actor.caller_user_id
    assert receipt.cost_usd == Decimal("0.25")


@pytest.mark.parametrize("kind", ["tool", "mcp_server"])
async def test_resolved_tool_revision_survives_runtime_config(db, kind):
    from app.chat_recovery.fence import credential_pins
    from tests.authz.e01_support import seed
    from tests.authz.f05_support import (
        CALLER,
        bind,
        enforce,
        per_user_server,
        per_user_tool,
        run_config,
        secret,
        shared_agent,
    )

    await seed(db)
    agent = await shared_agent(db)
    resource = await (per_user_tool if kind == "tool" else per_user_server)(db, agent)
    mine = await secret(db, CALLER, "fixture")
    await bind(db, CALLER, kind, resource.id, mine)
    principal = f"user:{CALLER}"
    authz = enforce(
        (principal, "can_run", f"agent:{agent.id}"), (principal, "can_use", f"{kind}:{resource.id}")
    )
    tools = await run_config(db, agent, authz)
    cfg = AgentConfig(
        "test", "mock", None, None, "", tools, "test", org_context=unit_context(CALLER)
    )
    assert credential_pins(cfg) == ((mine.id, mine.connection_revision),)


async def test_fresh_permission_decision_before_lock(db, monkeypatch):
    from app.authz import execution_access
    from app.authz.run_decisions import fresh_run_decision_scope, run_decision_scope

    _, actor, token = await owned(db)
    scopes = []

    async def check(snapshot, context):
        with run_decision_scope() as active:
            scopes.append(active)
        return False

    monkeypatch.setattr(execution_access, "authorize_shared_tree", check)
    with fresh_run_decision_scope() as earlier:
        earlier.seal()
        for _ in range(2):
            result = await execution_access.check_access(
                db, actor.participant_id, "model", execution_access.Pins(token.tenant)
            )
            assert result.allowed
            await db.commit()
    assert len(scopes) == 2 and scopes[0] is not scopes[1]
    assert all(
        s is not earlier and s.sealed and s.consistency == "HIGHER_CONSISTENCY" for s in scopes
    )
