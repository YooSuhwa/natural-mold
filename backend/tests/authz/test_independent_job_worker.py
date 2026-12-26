"""A committed independent handoff starts through the durable queue and guarded lease."""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from functools import partial, wraps
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import checkpointer, prepared_run_inputs
from app.agent_runtime.langgraph_agent_stream_runner import resume_agent_stream_langgraph
from app.approvals import recording
from app.authz.independent_job_execution import authorize_independent_job_execution
from app.authz.org_context import OrgContext
from app.config import settings
from app.database import Base, platform_session
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.models.agent_subagent import AgentSubAgentLink
from app.models.approval_grant import ApprovalGrant
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.execution_contract import (
    Attempt,
    BudgetPeriod,
    ChargeLink,
    ExecutionRequest,
    Reservation,
)
from app.models.independent_chat_job import IndependentChatJob
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.memory import UserMemorySettings
from app.models.model import Model
from app.models.organization import OrganizationMember, Tenant
from app.models.spend_event import SpendEvent
from app.schemas.independent_chat_job import IndependentJobCreate
from app.services import (
    conversation_run_worker,
    prepared_conversation_executor,
    prepared_conversation_start,
)
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_agent_context import resolve_agent_context
from app.services.conversation_run_prepared_recovery import terminalize_orphaned_prepared_runs
from app.services.conversation_run_queue_worker import recover_conversation_queue
from app.services.conversation_run_service import sweep_stale_conversation_runs
from app.services.conversation_run_state import transition_run
from app.services.conversation_run_worker import start_conversation_run
from app.services.independent_job_notifications import reconcile_job_approval
from app.services.independent_jobs import accept_independent_job
from tests.authz import prepared_adapter_testkit as akit
from tests.authz import prepared_materialization_testkit as kit
from tests.authz import prepared_queue_testkit as qkit
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession, make_user
from tests.feature_setting_helpers import company_allows_independent_work
from tests.test_agent_lifecycle_run_ownership import _seed_execution_tree

pytestmark = pytest.mark.asyncio


@dataclass
class Handoff:
    job: IndependentChatJob
    context: OrgContext
    factory: kit.ScriptedFactory
    server: kit.FakeMcpServer
    model_name: str


@pytest.fixture
async def handoff(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> Handoff:
    root, child, conversation = await _seed_execution_tree(db)
    model = await db.get(Model, child.model_id)
    assert model is not None
    model.provider = "anthropic"
    child.runtime_policy = {"version": 1}
    with_approval = getattr(request, "param", None) == "approval"
    if with_approval:
        model.cost_per_input_token = Decimal("0.000001")
        model.cost_per_output_token = Decimal("0.000004")
        model.max_output_tokens = 100
        tenant = await db.get_one(Tenant, child.tenant_id)
        tenant.limits = {**tenant.limits, "monthly_spend_limit": "1"}
        service = McpServer(
            tenant_id=child.tenant_id,
            org_id=child.org_id,
            user_id=child.user_id,
            name="Lookup",
            transport="streamable_http",
            url="https://mcp.test/a",
            is_system=False,
        )
        db.add(service)
        await db.flush()
        tool = McpTool(server_id=service.id, name="lookup", input_schema={"type": "object"})
        db.add(tool)
        await db.flush()
        db.add(AgentMcpToolLink(agent_id=child.id, mcp_tool_id=tool.id))
    db.add(UserMemorySettings(user_id=child.user_id, memory_write_policy="off"))
    await db.commit()
    ctx = unit_context(root.user_id)
    accepted = await admit_chat_execution(
        db, OwnedExecutionRequest(conversation.id, root.id, ctx, "chat", "parent")
    )
    parent = await db.get(ConversationRun, accepted.run_id)
    assert parent is not None
    await transition_run(db, parent, "running", worker_instance_id="parent")
    await transition_run(db, parent, "completed")
    await db.commit()

    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(settings, "chat_work_notifications_enabled", True)
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    create = IndependentJobCreate(request_id=uuid4(), target_id=child.id, instruction="research")
    handoff = await accept_independent_job(db, conversation, parent.id, create, ctx)
    await db.commit()
    kit.fresh_registry(monkeypatch)
    monkeypatch.setattr(conversation_run_worker, "get_checkpointer", checkpointer.get_checkpointer)
    akit.patch_keys(monkeypatch)
    for module in (prepared_conversation_start, prepared_conversation_executor):
        monkeypatch.setattr(module, "prepared_run_root", lambda: tmp_path / "leases")
    call = AIMessage(
        "",
        tool_calls=[{"name": "lookup", "args": {}, "id": "lookup-1"}],
        usage_metadata={"input_tokens": 10, "output_tokens": 4, "total_tokens": 14},
    )
    factory = kit.ScriptedFactory(
        {model.model_name: [call if with_approval else AIMessage("result")]}
    )
    server = kit.FakeMcpServer()
    server.install(monkeypatch)
    monkeypatch.setattr(
        "app.services.moldy_turns.platform_session", partial(platform_session, maker=TestSession)
    )
    monkeypatch.setattr(
        prepared_run_inputs, "materializer_seams", lambda: kit.seams(factory, server)
    )
    return Handoff(handoff.job, ctx, factory, server, model.model_name)


@pytest.fixture
async def aged_handoff(db: AsyncSession, handoff: Handoff) -> Handoff:
    child = await db.get(ConversationRun, handoff.job.child_run_id)
    assert child is not None
    claimed = await db.scalar(
        select(ConversationRunInput).where(ConversationRunInput.run_id == child.id)
    )
    assert claimed is not None
    old = utc_now_naive() - timedelta(seconds=settings.chat_run_stale_after_seconds + 3600)
    child.created_at = child.updated_at = old
    claimed.created_at = claimed.updated_at = claimed.claimed_at = old
    await db.commit()
    return handoff


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
@pytest.mark.parametrize("revoke", [False, True])
async def test_stale_sweep_then_restart_claims_aged_child_only_once_after_parent_finished(
    db: AsyncSession, aged_handoff: Handoff, revoke: bool
) -> None:
    job = aged_handoff.job
    if revoke:
        link = await db.get(AgentSubAgentLink, (job.parent_agent_id, job.child_agent_id))
        assert link is not None
        await db.delete(link)
        await db.commit()
    await sweep_stale_conversation_runs(session_factory=TestSession)
    waiting = await db.get(ConversationRun, job.child_run_id, populate_existing=True)
    assert waiting is not None and waiting.status == "queued" and waiting.is_active
    assert not kit.SENDS
    await recover_conversation_queue()
    child = await qkit.await_run(job.child_run_id)
    if revoke:
        assert child.status == "failed"
        assert not kit.SENDS
    else:
        assert child.status == "completed", child.error_code
        assert child.runtime_materialization_sha256
        assert len(kit.SENDS) == 1
    assert await recover_conversation_queue() == 0
    assert len(kit.SENDS) == int(not revoke)
    outbox = Base.metadata.tables["chat_notification_outbox"]

    count = await db.scalar(
        select(func.count())
        .select_from(outbox)
        .where(
            outbox.c.source_id == job.id,
            outbox.c.kind == "chat_task.completed",
        )
    )
    assert count == int(not revoke)


@pytest.mark.parametrize(
    "evidence",
    [
        "missing-job",
        "missing-input",
        "input-failed",
        "wrong-request",
        "foreign-conversation",
        "foreign-user",
        "wrong-input-source",
        "wrong-agent",
        "ordinary-dialog",
        "resume",
        "unattributed",
        "worker",
        "started",
        "heartbeat",
        "marker",
        "model-attempt",
        "tool-receipt",
    ],
)
async def test_stale_sweep_does_not_rescue_unproven_handoffs(
    db: AsyncSession, aged_handoff: Handoff, evidence: str
) -> None:
    job = aged_handoff.job
    child = await db.get(ConversationRun, job.child_run_id)
    assert child is not None
    claimed = await db.scalar(
        select(ConversationRunInput).where(ConversationRunInput.run_id == child.id)
    )
    assert claimed is not None
    match evidence:
        case "missing-job":
            await db.delete(job)
        case "missing-input":
            await db.delete(claimed)
        case "input-failed":
            claimed.status = "failed"
        case "wrong-request":
            claimed.client_request_id = str(uuid4())
        case "foreign-conversation":
            claimed.conversation_id = job.parent_conversation_id
        case "foreign-user":
            claimed.user_id = (await make_user(db)).id
        case "wrong-input-source":
            claimed.source = "steer"
        case "wrong-agent":
            claimed.agent_id = job.parent_agent_id
        case "ordinary-dialog":
            conversation = await db.get(Conversation, child.conversation_id)
            assert conversation is not None
            conversation.source = "ui"
        case "resume":
            child.source = "resume"
        case "unattributed":
            child.run_source = None
        case "worker":
            child.worker_instance_id = "previous-process"
        case "started":
            child.started_at = child.created_at
        case "heartbeat":
            child.heartbeat_at = child.created_at
        case "marker":
            child.runtime_materialized_at = child.created_at
            child.runtime_materialization_sha256 = "a" * 64
        case "model-attempt":
            child.recovery_model_attempts = {"calls": {"persisted-call": 1}}
        case "tool-receipt":
            db.add(
                ConversationRunToolReceipt(
                    run_id=child.id,
                    tenant_id=job.tenant_id,
                    org_id=job.org_id,
                    tool_call_id="write",
                    tool_name="notify",
                    arguments_sha256="b" * 64,
                    effect_kind="external_write",
                    status="started",
                    owner_generation=1,
                )
            )
    await db.commit()
    await sweep_stale_conversation_runs(session_factory=TestSession)
    await db.refresh(child)
    assert child.status == "stale" and not child.is_active
    assert await recover_conversation_queue() == 0
    assert not kit.SENDS


async def test_stale_sweep_leaves_a_handoff_whose_only_receipt_was_refused_to_the_queue(
    db: AsyncSession, aged_handoff: Handoff
) -> None:
    """Tool connection card 3-7: a write the provider refused for authentication
    (``auth_rejected``) had no effect, so its receipt is no evidence of a start."""
    job = aged_handoff.job
    db.add(
        ConversationRunToolReceipt(
            run_id=job.child_run_id,
            tenant_id=job.tenant_id,
            org_id=job.org_id,
            tool_call_id="write",
            tool_name="notify",
            arguments_sha256="b" * 64,
            effect_kind="external_write",
            status="auth_rejected",
            result_json={"tool_call_id": "write", "status": "error"},
            owner_generation=1,
        )
    )
    await db.commit()
    await sweep_stale_conversation_runs(session_factory=TestSession)
    waiting = await db.get(ConversationRun, job.child_run_id, populate_existing=True)
    assert waiting is not None and waiting.status == "queued" and waiting.is_active


async def test_missing_durable_parent_cannot_turn_child_into_ordinary_chat(
    db: AsyncSession, handoff: Handoff
) -> None:
    job, ctx = handoff.job, handoff.context
    conversation_id, run_id = job.child_conversation_id, job.child_run_id
    await db.delete(job)
    await db.commit()
    with pytest.raises(AppError) as exc:
        await authorize_independent_job_execution(
            db, run_id=run_id, conversation_id=conversation_id, context=ctx
        )
    assert exc.value.code == "independent_job_unavailable"


async def test_completed_child_refuses_new_unrelated_run(
    db: AsyncSession, handoff: Handoff
) -> None:
    job, ctx = handoff.job, handoff.context
    child = await db.get(ConversationRun, job.child_run_id)
    assert child is not None
    await transition_run(db, child, "running", worker_instance_id="test")
    await transition_run(db, child, "completed")
    await db.commit()
    with pytest.raises(HTTPException, match="Independent work"):
        await admit_chat_execution(
            db,
            OwnedExecutionRequest(job.child_conversation_id, job.child_agent_id, ctx, "chat", ""),
        )


async def test_orphaned_materialized_child_is_never_relaunched_with_ordinary_lease_off(
    db: AsyncSession, handoff: Handoff
) -> None:
    job = handoff.job
    await db.execute(
        update(ConversationRun)
        .where(ConversationRun.id == job.child_run_id)
        .values(
            status="running",
            worker_instance_id="lost",
            runtime_materialized_at=utc_now_naive(),
            runtime_materialization_sha256="a" * 64,
            heartbeat_at=utc_now_naive() - timedelta(days=1),
        )
    )
    await db.commit()
    assert await terminalize_orphaned_prepared_runs(
        session_factory=TestSession, stale_before=utc_now_naive() - timedelta(minutes=1)
    ) == [job.child_run_id]
    failed = await qkit.await_run(job.child_run_id)
    assert (failed.status, failed.error_code) == ("failed", "prepared_run_lease_missing")
    assert await recover_conversation_queue() == 0
    assert not kit.SENDS


@pytest.mark.parametrize("handoff", ["approval"], indirect=True)
async def test_child_approves_one_tool_after_parent_finished(
    db: AsyncSession, handoff: Handoff, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _decide_child_tool(db, handoff, monkeypatch, approve=True)


@pytest.mark.parametrize("handoff", ["approval"], indirect=True)
async def test_child_rejects_one_tool_after_parent_finished(
    db: AsyncSession, handoff: Handoff, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _decide_child_tool(db, handoff, monkeypatch, approve=False)


async def _decide_child_tool(
    db: AsyncSession, handoff: Handoff, monkeypatch: pytest.MonkeyPatch, *, approve: bool
) -> None:
    job, ctx = handoff.job, handoff.context
    decision = {"type": "approve"} if approve else {"type": "reject", "message": "No lookup"}
    results: list[ToolMessage] = []
    generate = kit.GuardedScriptedModel._agenerate

    @wraps(generate)
    async def capture(
        model: kit.GuardedScriptedModel, messages: list[Any], *args: Any, **kwargs: Any
    ) -> Any:
        results.extend(
            m for m in messages if isinstance(m, ToolMessage) and m.tool_call_id == "lookup-1"
        )
        return await generate(model, messages, *args, **kwargs)

    monkeypatch.setattr(kit.GuardedScriptedModel, "_agenerate", capture)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", False)
    monkeypatch.setattr(
        "app.services.conversation_run_execution.record_interrupted_run_best_effort", AsyncMock()
    )
    await recover_conversation_queue()
    first = await qkit.await_run(job.child_run_id)
    assert first.status == "interrupted", first.error_code
    assert handoff.server.calls == 0
    assert handoff.server.discoveries == 0
    await _check_child_spend(handoff, first)
    response = AIMessage(
        "done", usage_metadata={"input_tokens": 12, "output_tokens": 5, "total_tokens": 17}
    )
    handoff.factory.scripts = {handoff.model_name: [response]}
    resume = OwnedExecutionRequest(
        job.child_conversation_id,
        job.child_agent_id,
        ctx,
        "chat",
        None,
        run_source="resume",
        parent_run_id=first.id,
        interrupt_id=first.interrupt_id,
    )
    with pytest.raises(AppError) as pending:
        await admit_chat_execution(db, resume)
    assert pending.value.code == "independent_job_approval_sync_pending"
    assert pending.value.status == 409 and pending.value.details == {"retryable": True}
    assert handoff.server.calls == 0
    await db.rollback()
    await db.refresh(job)
    assert await reconcile_job_approval(db, job.id, ctx)
    await db.commit()
    accepted = await admit_chat_execution(db, resume)
    assert first.interrupt_id
    answer = {"decisions": [decision]}
    [approval] = await recording.claim_resume(
        db,
        parent_run_id=first.id,
        actor_id=ctx.user_id,
        resumed_run_id=accepted.run_id,
        responses={first.interrupt_id: answer},
    )
    await db.commit()
    user = CurrentUser(id=ctx.user_id, email="user@example.test", name="User")
    cfg = await resolve_agent_context(db, job.child_conversation_id, user, context=ctx)
    assert cfg.steer_store is None
    await db.commit()
    await start_conversation_run(
        run_id=accepted.run_id,
        conversation_id=job.child_conversation_id,
        cfg=cfg,
        user=user,
        input_payload=answer,
        moldy_source="resume",
        executor_fn=resume_agent_stream_langgraph,
    )
    resumed = await qkit.await_run(accepted.run_id)
    assert resumed.status == "completed", resumed.error_code
    assert resumed.id != first.id and resumed.parent_run_id == first.id
    grant = (
        await db.scalars(
            select(ApprovalGrant).where(ApprovalGrant.approval_request_id == approval.id)
        )
    ).one()
    assert grant.run_id == first.id and grant.tool_call_id == "lookup-1"
    assert grant.decided_by == ctx.user_id
    if approve:
        assert grant.status == "consumed" and grant.consumed_run_id == resumed.id
        assert grant.consumed_at is not None
    else:
        assert grant.status == "rejected" and grant.consumed_run_id is None
        assert grant.consumed_at is None
    assert await recover_conversation_queue() == 0
    assert len(kit.SENDS) == 2
    assert handoff.server.discoveries == 0
    [result] = results
    if approve:
        assert handoff.server.calls == 1
        assert result.status == "success" and "mcp" in result.text
    else:
        assert handoff.server.calls == 0
        assert result.status == "error" and "No lookup" in result.text
    await _check_child_spend(handoff, first, resumed)


async def _check_child_spend(
    handoff: Handoff, first: ConversationRun, resumed: ConversationRun | None = None
) -> None:
    """The paused turn and its continuation each own just their model send."""
    expected = {str(first.id): (10, 4, Decimal("0.000026"))}
    if resumed:
        expected[str(resumed.id)] = (12, 5, Decimal("0.000032"))
    tenant_id = handoff.context.tenant_id
    async with TestSession() as view:
        rows = await view.execute(
            select(ExecutionRequest.source_id, Attempt, Reservation, SpendEvent)
            .join(Attempt, Attempt.request_id == ExecutionRequest.request_id)
            .join(Reservation, Reservation.effect_id == Attempt.effect_id)
            .join(ChargeLink, ChargeLink.attempt_id == Attempt.attempt_id)
            .join(SpendEvent, SpendEvent.event_id == ChargeLink.spend_event_id)
            .where(
                ExecutionRequest.tenant_id == tenant_id, ExecutionRequest.source_kind == "llm_run"
            )
        )
        events = set()
        for source_id, attempt, reservation, event in rows:
            tokens_in, tokens_out, cost = expected.pop(source_id)
            assert attempt.outcome == "success" and attempt.purpose == "chat"
            assert (event.user_id, event.agent_id) == (
                handoff.context.user_id,
                handoff.job.child_agent_id,
            )
            assert (event.tokens_in, event.tokens_out, event.cost_source) == (
                tokens_in,
                tokens_out,
                "catalog",
            )
            assert reservation.state == "settled" and reservation.max_amount >= cost
            assert reservation.actual_amount == event.cost_usd == cost
            events.add(event.event_id)
        assert not expected
        assert (
            set(
                await view.scalars(
                    select(SpendEvent.event_id).where(SpendEvent.tenant_id == tenant_id)
                )
            )
            == events
        )
        [period] = (
            await view.scalars(
                select(BudgetPeriod).where(
                    BudgetPeriod.tenant_id == tenant_id, BudgetPeriod.axis == "tenant"
                )
            )
        ).all()
        assert period.held == 0
        assert period.posted == Decimal("0.000058" if resumed else "0.000026")


@pytest.mark.parametrize("weekly", [True, False])
async def test_recovered_child_rechecks_new_spend_cap_before_its_first_send(
    db: AsyncSession, handoff: Handoff, weekly: bool
) -> None:
    if weekly:
        member = await db.get_one(
            OrganizationMember, (handoff.context.org_id, handoff.context.user_id)
        )
        member.weekly_spend_limit = Decimal(0)
    else:
        tenant = await db.get_one(Tenant, handoff.context.tenant_id)
        tenant.limits = {**tenant.limits, "monthly_spend_limit": "0"}
    await db.commit()
    await recover_conversation_queue()
    child = await qkit.await_run(handoff.job.child_run_id)
    assert child.status == "failed"
    assert child.error_code == "quota_exceeded"
    assert (
        await db.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.run_id == str(child.id), AuditEvent.action == "conversation.run_failed"
            )
        )
        == 1
    )
    assert not kit.SENDS


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_active_child_stops_before_another_send_when_parent_delegation_is_revoked(
    db: AsyncSession, handoff: Handoff, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = AIMessage("", tool_calls=[{"name": "ls", "args": {"path": "/"}, "id": "list-1"}])
    handoff.factory.scripts = {handoff.model_name: [first, AIMessage("should not run")]}
    generate = kit.GuardedScriptedModel._agenerate

    async def revoke_after_send(model: kit.GuardedScriptedModel, *args: Any, **kwargs: Any) -> Any:
        response = await generate(model, *args, **kwargs)
        async with TestSession() as external:
            link = await external.get(
                AgentSubAgentLink, (handoff.job.parent_agent_id, handoff.job.child_agent_id)
            )
            assert link is not None
            await external.delete(link)
            await external.commit()
        return response

    monkeypatch.setattr(kit.GuardedScriptedModel, "_agenerate", revoke_after_send)
    await recover_conversation_queue()
    child = await qkit.await_run(handoff.job.child_run_id)
    assert child.status == "failed", child.error_code
    assert [handoff.model_name] == kit.SENDS
    assert await recover_conversation_queue() == 0
