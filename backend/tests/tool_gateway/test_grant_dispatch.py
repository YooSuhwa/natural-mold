"""Execute the same decision path for real and simulated tool transports."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import recording, service
from app.models import (
    ApprovalGrant,
    ApprovalRequest,
    AuditEvent,
    Conversation,
    ConversationRun,
    ConversationRunToolReceipt,
    ResourcePolicy,
)
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.resource_policy import ToolCallWindow
from app.tool_gateway.approval_targets import Subject, current_target
from app.tool_gateway.contracts import (
    ExecutorKind,
    PreparedCall,
    ToolCallContext,
    ToolDescriptor,
    ToolResult,
)
from app.tool_gateway.gateway import Gateway
from app.tools.risk import ToolRiskLevel, ToolRiskMetadata
from app.tools.tiers import builtin_tier, tool_tier
from tests.authz.g03_support import seed_conversation
from tests.test_approval_requests import _interrupted_run, _record


class Delivery:
    kind: ExecutorKind = "builtin"
    descriptor = ToolDescriptor(
        "builtin:send_note",
        "builtin",
        "send_note",
        (),
        "send_note",
        "Send a note",
        {"type": "object"},
        "a" * 64,
        "b" * 64,
        ToolRiskMetadata(ToolRiskLevel.EXTERNAL_MUTATION, True),
        "none",
    )

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def describe(self, ctx: ToolCallContext) -> Sequence[ToolDescriptor]:
        return (self.descriptor,)

    async def invoke(
        self, ctx: ToolCallContext, call: PreparedCall, account: Any, *, deadline: float
    ) -> ToolResult:
        self.sent.append(call.call_id)
        return ToolResult("success", "delivered")


def limit_one_call(
    db: AsyncSession, run: ConversationRun, monkeypatch: pytest.MonkeyPatch
) -> tuple[ResourcePolicy, Mock]:
    clock = Mock()
    clock.now.return_value = datetime(2026, 12, 1, tzinfo=UTC)
    monkeypatch.setattr("app.tool_gateway.limits.datetime", clock)
    policy = ResourcePolicy(
        tenant_id=run.tenant_id,
        resource_key=Delivery.descriptor.resource_key,
        max_calls_per_minute=1,
    )
    db.add(policy)
    return policy, clock


async def _setup(
    db: AsyncSession,
    *,
    conversation: Conversation | None = None,
    tool: ToolDescriptor = Delivery.descriptor,
    ask: bool = True,
    schedule: bool = False,
    edited: bool = False,
    rejected: bool = False,
    previous: dict[str, Any] | None = None,
) -> tuple[ToolCallContext, PreparedCall, ConversationRun]:
    conversation = conversation or await seed_conversation(db)
    original = await _interrupted_run(db, conversation)
    original.run_source = "TRIGGER" if schedule else "CHAT"
    args = {"count": 1}
    call = PreparedCall(tool, "call", args)
    scope = Subject(conversation.tenant_id, conversation.org_id, conversation.user_id)
    target, _ = await current_target(
        db,
        scope,
        tool.resource_key,
        args,
        definition=tool.definition_fingerprint,
        destination=tool.destination_fingerprint,
    )
    if ask:
        item = service.PendingInterrupt(
            "card",
            {
                "action_requests": [{"name": tool.call_name, "tool_call_id": "call", "args": args}],
                "review_configs": [
                    {
                        "action_name": tool.call_name,
                        "allowed_decisions": ["approve", "edit", "reject"],
                        "approval_target": {**target.identity(), **(previous or {})},
                    }
                ],
            },
        )
        await _record(db, original, item)
    resumed = ConversationRun(
        conversation_id=original.conversation_id,
        agent_id=original.agent_id,
        user_id=original.user_id,
        org_id=original.org_id,
        tenant_id=original.tenant_id,
        source="resume",
        run_source=original.run_source,
        parent_run_id=original.id,
        status="running",
        owner_generation=1,
        is_active=True,
    )
    db.add(resumed)
    await db.flush()
    if ask:
        choice: dict[str, Any] = {"type": "reject" if rejected else "approve"}
        if edited:
            choice = {
                "type": "edit",
                "edited_action": {"name": tool.call_name, "args": {"count": 2}},
            }
            call = replace(call, arguments={"count": 2})
        await recording.claim_resume(
            db,
            parent_run_id=original.id,
            actor_id=original.user_id,
            responses={"card": {"decisions": [choice]}},
            resumed_run_id=resumed.id,
        )
    await db.commit()
    ctx = ToolCallContext(
        tenant_id=str(scope.tenant_id),
        org_id=str(scope.org_id),
        user_id=str(scope.user_id),
        run_id=str(resumed.id),
        conversation_id=str(conversation.id),
    )
    return ctx, call, resumed


@asynccontextmanager
async def _archived_admission(
    db: AsyncSession, gateway: Gateway
) -> AsyncIterator[tuple[ToolCallContext, PreparedCall, ConversationRun]]:
    from app.agent_runtime.lease_dispatch_permit import open_dispatch_permit
    from app.agent_runtime.prepared_run_registry import get_prepared_run_registry
    from app.agent_runtime.runtime_config import PreparedRunBinding
    from app.agent_runtime.runtime_hydration_guard import post_marker_execution
    from app.models.organization import Organization
    from app.tool_gateway.availability import admitted_external_call
    from tests.authz.prepared_run_testkit import lease
    from tests.conftest import TestSession

    ctx, call, run = await _setup(db)
    conversation = await db.get_one(Conversation, run.conversation_id)
    assert run.tenant_id and run.org_id and conversation.agent_id
    binding = PreparedRunBinding(
        run.tenant_id,
        run.org_id,
        run.user_id,
        conversation.agent_id,
        run.conversation_id,
        run.id,
        str(run.conversation_id),
    )
    registry = get_prepared_run_registry()
    token = registry.reserve(binding)
    prepared = replace(
        lease(binding, token),
        descriptor_ids=frozenset({"tool:root:send_note"}),
        tool_access={"root/send_note": "resolved_external"},
    )
    await registry.stage(prepared)
    registry.activate(run.id, token=token, digest=prepared.digest)
    try:
        organization = await db.get_one(Organization, run.org_id)
        organization.status, organization.archived_at = "archived", datetime.now(UTC)
        await db.commit()
        with post_marker_execution(str(run.id)):
            assert (await gateway.execute(ctx, call)).outcome == "refused"
            async with open_dispatch_permit(
                prepared,
                kind="tool",
                descriptor_id="tool:root:send_note",
                allowed_descriptors=prepared.descriptor_ids,
                session_factory=TestSession,
            ) as permit:
                assert permit.archived_bypass
                with admitted_external_call(prepared, call.descriptor, call.call_id):
                    yield ctx, call, run
    finally:
        await registry.terminalize(run.id)


async def test_archived_lease_still_requires_the_exact_grant_and_finishes_its_receipt(
    db: AsyncSession,
) -> None:
    executor = Delivery()
    gateway = Gateway(executor, timeout_seconds=30)
    async with _archived_admission(db, gateway) as (ctx, call, run):
        other = replace(call, call_id="another")
        assert (await gateway.execute(ctx, other)).outcome == "refused"
        assert (await gateway.execute(ctx, call)).outcome == "success"
    grant = await db.scalar(select(ApprovalGrant))
    assert grant and grant.status == "consumed" and grant.consumed_run_id == run.id
    receipt = await db.get_one(ConversationRunToolReceipt, (run.id, call.call_id))
    assert receipt.outcome == "success" and receipt.approval_grant_id == grant.id
    assert executor.sent == [call.call_id]


@pytest.mark.parametrize("revoked", ["user", "tenant", "organization_member"])
async def test_archived_lease_rechecks_the_actor_after_the_permit(
    db: AsyncSession, revoked: str
) -> None:
    from app.models.organization import OrganizationMember, Tenant
    from app.models.user import User

    executor = Delivery()
    gateway = Gateway(executor, timeout_seconds=30)
    async with _archived_admission(db, gateway) as (ctx, call, run):
        if revoked == "tenant":
            (await db.get_one(Tenant, run.tenant_id)).status = "suspended"
        elif revoked == "user":
            (await db.get_one(User, run.user_id)).is_active = False
        else:
            member = await db.get_one(OrganizationMember, (run.org_id, run.user_id))
            member.status = "removed"
        await db.commit()
        assert (await gateway.execute(ctx, call)).outcome == "refused"
    grant = await db.scalar(select(ApprovalGrant))
    assert grant and grant.status == "approved" and grant.consumed_at is None
    assert await db.get(ConversationRunToolReceipt, (run.id, call.call_id)) is None
    assert executor.sent == []


@pytest.mark.parametrize("edited", [False, True])
async def test_a_grant_is_consumed_only_for_the_exact_dispatch(
    db: AsyncSession, edited: bool
) -> None:
    ctx, call, resumed = await _setup(db, edited=edited)
    executor = Delivery()
    gateway = Gateway(executor, timeout_seconds=30)
    assert (await gateway.execute(ctx, call)).outcome == "success"
    assert (await gateway.execute(ctx, call)).outcome == "refused"
    grant = await db.scalar(select(ApprovalGrant))
    assert grant and grant.status == "consumed" and grant.consumed_run_id == resumed.id
    receipt = await db.get_one(ConversationRunToolReceipt, (resumed.id, call.call_id))
    assert receipt.outcome == "success" and receipt.approval_grant_id == grant.id
    assert executor.sent == ["call"]


@pytest.mark.parametrize(
    ("previous", "reason"),
    [
        ({"destination_fingerprint": "a" * 64}, "destination_changed"),
        ({"definition_fingerprint": "b" * 64}, "definition_changed"),
        ({"connection_ref": "old"}, "account_changed"),
        ({"connection_revision": "d" * 64}, "account_changed"),
        ({"risk_tier": 2}, "tier_changed"),
        ({}, "arguments_changed"),
    ],
)
@pytest.mark.parametrize("schedule", [False, True], ids=["chat", "schedule"])
async def test_changed_inputs_invalidate_and_reask(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    schedule: bool,
    previous: dict[str, Any],
    reason: str,
) -> None:
    ctx, call, _ = await _setup(db, schedule=schedule, previous=previous)
    if not previous:
        call = replace(call, arguments={"count": 4})
    prompts = []
    monkeypatch.setattr("app.tool_gateway.approvals.interrupt", prompts.append)
    executor = Delivery()
    result = await Gateway(executor, timeout_seconds=30).execute(replace(ctx, config={}), call)
    assert result.outcome == "refused" and not executor.sent
    [prompt] = prompts
    [action] = prompt["action_requests"]
    assert action["args"] == call.arguments and action["approval_reason"] == reason
    grant = await db.scalar(select(ApprovalGrant))
    assert grant and grant.status == "invalidated" and grant.invalid_reason == reason


async def test_a_scheduled_high_risk_call_asks_unless_it_is_preapproved_now(
    db: AsyncSession,
) -> None:
    ctx, call, _ = await _setup(db, ask=False, schedule=True)
    executor = Delivery()
    gateway = Gateway(executor, timeout_seconds=30)
    assert (await gateway.execute(ctx, call)).reason == "approval_required"
    policy = ResourcePolicy(
        tenant_id=UUID(str(ctx.tenant_id)),
        resource_key=call.descriptor.resource_key,
        preapprove_tier3=True,
        preapproved_fingerprint=builtin_tier("send_note").tool_fingerprint,
    )
    db.add(policy)
    await db.commit()
    assert (await gateway.execute(ctx, call)).outcome == "success"
    policy.preapprove_tier3 = False
    await db.commit()
    next_call = replace(call, call_id="other")
    assert (await gateway.execute(ctx, next_call)).reason == "approval_required"
    assert executor.sent == ["call"]


async def test_an_outdated_approval_cannot_authorize_a_retry(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APPROVAL_GRANTS_ENFORCED", "false")
    ctx, call, resumed = await _setup(db, previous={"connection_ref": "old"})
    transport = Delivery()
    gateway = Gateway(transport, timeout_seconds=30)
    changed = await gateway.execute(ctx, call)
    assert (changed.outcome, changed.reason) == ("refused", "account_changed")
    retry = await gateway.execute(ctx, call)
    assert (retry.outcome, retry.reason) == ("refused", "approval_unavailable")
    assert not transport.sent
    assert await db.get(ConversationRunToolReceipt, (resumed.id, call.call_id)) is None
    grant = await db.scalar(select(ApprovalGrant))
    assert grant and grant.status == "invalidated" and grant.consumed_at is None


async def _connected_note(
    db: AsyncSession, conversation: Conversation
) -> tuple[Delivery, ResourceCredentialBinding, str]:
    from tests.authz.d04_support import add_tool
    from tests.authz.f05_support import bind, secret

    tool = await add_tool(db, owner=conversation.user_id, name="send_note")
    account = await secret(db, conversation.user_id, "synthetic-note-material")
    tool.credential_mode = "per_user"
    tool.credential_definition_key = "http_bearer"
    tool.risk_tier = 3
    tool.parameters = {"url": "https://notes.example/private", "method": "POST"}
    await bind(db, conversation.user_id, "tool", tool.id, account)
    binding = (
        await db.scalars(
            select(ResourceCredentialBinding).filter_by(
                resource_type="tool",
                resource_id=tool.id,
                user_id=conversation.user_id,
                credential_id=account.id,
            )
        )
    ).one()
    delivery = Delivery()
    delivery.kind = "http"
    delivery.descriptor = replace(
        delivery.descriptor,
        resource_key=f"tool:{tool.id}",
        executor=delivery.kind,
        source_name=tool.definition_key,
        account_kind="per_user",
    )
    return delivery, binding, tool_tier(tool).tool_fingerprint


@pytest.mark.parametrize("connected", [False, True])
@pytest.mark.parametrize("retention", [True, False])
@pytest.mark.parametrize("decision", ["approved", "edited", "automatic", "rejected"])
async def test_deletion_audit_keeps_summary_and_omits_arguments(
    db: AsyncSession,
    connected: bool,
    retention: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decision: str,
) -> None:
    from app.authz.org_context import OrgContext
    from app.services.chat.conversations import delete_conversation
    from app.services.retention.conversations import delete_conversation_row
    from tests.authz.f05_support import secret

    conversation = await seed_conversation(db)
    if connected:
        delivery, binding, fingerprint = await _connected_note(db, conversation)
        key = f"tool:{binding.resource_id}"
        connection_ref = str(binding.credential_id)
    else:
        delivery, binding = Delivery(), None
        key = "builtin:send_note"
        fingerprint = builtin_tier("send_note").tool_fingerprint
        connection_ref = None
    ctx, call, resumed = await _setup(
        db,
        conversation=conversation,
        tool=delivery.descriptor,
        ask=decision != "automatic",
        edited=decision == "edited",
        rejected=decision == "rejected",
    )
    ctx = replace(ctx, credential_id=connection_ref)
    if decision == "automatic":
        db.add(
            ResourcePolicy(
                tenant_id=UUID(str(ctx.tenant_id)),
                resource_key=call.descriptor.resource_key,
                preapprove_tier3=True,
                preapproved_fingerprint=fingerprint,
            )
        )
        await db.commit()
    if decision != "rejected":
        sent = await Gateway(delivery, timeout_seconds=30).execute(ctx, call)
        assert sent.outcome == "success", sent.reason
    if binding is not None:
        replacement = await secret(db, conversation.user_id, "synthetic-replacement")
        binding.credential_id = replacement.id
        await db.commit()
        assert conversation.tenant_id
        subject = Subject(conversation.tenant_id, conversation.org_id, conversation.user_id)
        changed, _ = await current_target(db, subject, key, call.arguments)
        assert changed.connection_ref == str(replacement.id) != connection_ref
    resumed.status, resumed.is_active = "completed", False
    await db.commit()
    if retention:
        matching = select(Conversation.id).where(Conversation.id == conversation.id)
        assert await delete_conversation_row(db, conversation.id, matching)
    else:

        async def remove_thread(thread_id: str) -> None:
            assert thread_id == str(conversation.id)

        monkeypatch.setattr("app.agent_runtime.checkpointer.delete_thread", remove_thread)
        monkeypatch.setattr("app.agent_runtime.runtime_config._DATA_DIR", tmp_path)
        assert conversation.org_id and conversation.tenant_id
        scope = OrgContext(conversation.org_id, conversation.tenant_id, conversation.user_id)
        await delete_conversation(db, conversation, scope)
    await db.commit()
    assert (
        await db.scalar(select(Conversation.id).where(Conversation.id == conversation.id)) is None
    )
    row = (
        await db.scalars(
            select(AuditEvent).filter_by(
                action="tool.history_retained", target_id=str(conversation.id)
            )
        )
    ).one()
    expected_run = resumed.parent_run_id if decision == "rejected" else resumed.id
    assert row and row.trace_id and row.run_id == str(expected_run)
    assert row.event_metadata == {
        "agent_id": str(resumed.agent_id),
        "resource_key": key,
        "connection_ref": connection_ref,
        "risk_tier": 3,
        "decision": decision,
        "outcome": "not_executed" if decision == "rejected" else "success",
        "args_digest": service.digest(dict(call.arguments)),
    }


@pytest.mark.parametrize("edited", [False, True])
async def test_a_timely_decision_can_be_used_once_after_the_decision_deadline(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    edited: bool,
) -> None:
    from app.approvals import inbox

    approved_at = service.now() - timedelta(days=2)
    with monkeypatch.context() as earlier:
        earlier.setattr(service, "now", lambda: approved_at)
        ctx, call, resumed = await _setup(db, edited=edited)
    grant = (await db.scalars(select(ApprovalGrant).filter_by(tool_call_id=call.call_id))).one()
    card = await db.get_one(ApprovalRequest, grant.approval_request_id)
    for item in (grant, card):
        assert (
            item.decided_at
            and service.aware(item.decided_at) < service.aware(item.expires_at) < service.now()
        )
    assert await inbox.expire_due() == 0
    delivery = Delivery()
    gateway = Gateway(delivery, timeout_seconds=30)
    assert (await gateway.execute(ctx, call)).outcome == "success"
    assert (await gateway.execute(ctx, call)).outcome == "refused"
    assert delivery.sent == [call.call_id]
    await db.refresh(grant)
    assert grant.status == "consumed" and grant.consumed_run_id == resumed.id
    receipt = await db.get_one(ConversationRunToolReceipt, (resumed.id, call.call_id))
    assert receipt.approval_grant_id == grant.id and receipt.outcome == "success"


async def test_a_materialized_account_must_still_be_the_one_resolved_for_the_card() -> None:
    from hashlib import sha256

    from app.tool_gateway.approval_targets import ApprovalTarget

    credential = "account-a"
    revision = "2026-12-01T09:00:00"
    target = ApprovalTarget(
        "mcp:report",
        3,
        connection_ref=credential,
        connection_revision=sha256(f"{credential}:{revision}".encode()).hexdigest(),
    )
    ctx = ToolCallContext(credential_id=credential, connection_revision=revision)
    assert not target.connection_changed(ctx)
    assert target.connection_changed(replace(ctx, credential_id="account-b"))
    assert target.connection_changed(replace(ctx, connection_revision="2026-12-02T09:00:00"))
    assert target.connection_changed(replace(ctx, profile_id="a different profile"))


def test_mcp_recovery_tracks_the_approved_tool_and_account_across_refreshes() -> None:
    from app.chat_recovery.identity import recovery_runtime_digest
    from tests.agent_runtime.test_chat_recovery_identity import _config, _oauth

    cfg = _config()
    tool = {
        "definition_key": "mcp",
        "mcp_tool_id": "approved-tool",
        "mcp_server_id": "approved-server",
        "mcp_server_transport": "sse",
        "mcp_server_url": "https://example.test/sse",
        "mcp_reviewed_fingerprint": "a" * 64,
        "mcp_approved_definition": {"name": "report", "input_schema": {"type": "object"}},
    }

    def pin(token: str, revision: str, **changes: Any) -> str | None:
        auth = {"Authorization": f"Bearer {token}"}
        selected = {**tool, "mcp_transport_headers": auth, **changes}
        resolved = _oauth(replace(cfg, tools_config=[selected]), token, revision)
        return recovery_runtime_digest(resolved, version=2)

    stored = pin("previous", "account-1")
    assert stored and pin("refreshed", "account-1") == stored
    assert pin("refreshed", "account-2") != stored
    assert pin("previous", "account-1", mcp_server_url="https://new.example.test") != stored
    assert pin("previous", "account-1", mcp_reviewed_fingerprint=None) is None


async def test_a_live_recheck_stops_before_the_worker_reserves_a_write(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from langgraph.errors import GraphInterrupt

    from app.agent_runtime.recovery_tool_middleware import RecoveryToolMiddleware
    from app.chat_recovery.fence import claim_run_owner, run_fence_scope
    from app.tool_gateway import dispatch
    from app.tool_gateway.langchain import GatewayTool
    from tests.test_chat_recovery_tool_receipts import request

    ctx, call, run = await _setup(db, ask=False)
    run.owner_generation = 0
    fence = claim_run_owner(run, "worker")
    await db.commit()
    transport = Delivery()
    adapter = GatewayTool(call.descriptor, Gateway(transport, timeout_seconds=30), ctx)
    pending = request(adapter, text="delivery")
    worker = RecoveryToolMiddleware()

    def pause(_: PreparedCall, decision: Any) -> None:
        assert decision.reask == "approval_required"
        raise GraphInterrupt()

    async def invoke(req: Any) -> Any:
        return await adapter.ainvoke(
            req.tool_call, config={"configurable": {"moldy_run_id": str(run.id)}}
        )

    monkeypatch.setattr(dispatch, "reask", pause)
    with run_fence_scope(fence), pytest.raises(GraphInterrupt):
        await worker.awrap_tool_call(pending, invoke)
    assert not transport.sent
    assert await db.scalar(select(ConversationRunToolReceipt).filter_by(run_id=run.id)) is None


async def test_prepare_reads_current_decisions_without_consuming_or_invalidating(
    db: AsyncSession,
) -> None:
    from app.tool_gateway.contracts import Allow, Deny, NeedsApproval, NeedsConnection

    ctx, call, _ = await _setup(db)
    actor = Delivery()
    gateway = Gateway(actor, timeout_seconds=30)

    async def prepare(args: dict[str, int]) -> Any:
        return await gateway.prepare(ctx, call.call_id, call.descriptor.call_name, args)

    assert isinstance(await prepare({"count": 1}), Allow)
    assert isinstance(await prepare({"count": 5}), NeedsApproval)
    assert await db.scalar(select(ApprovalGrant.status)) == "approved"
    actor.descriptor = replace(actor.descriptor, account_kind="per_user")
    assert isinstance(await prepare({"count": 1}), NeedsConnection)
    actor.descriptor = call.descriptor
    assert not actor.sent
    assert await db.scalar(select(ConversationRunToolReceipt)) is None
    assert (await gateway.execute(ctx, call)).outcome == "success"
    assert isinstance(await prepare({"count": 1}), Deny)


@pytest.mark.parametrize("mode", ["fixed", "per_user"])
async def test_the_reviewed_connection_uses_the_registered_run_identity(
    db: AsyncSession, mode: str
) -> None:
    from app.tool_gateway.contracts import Allow, NeedsApproval
    from tests.authz.e01_support import seed
    from tests.authz.f05_support import (
        CALLER,
        OWNER,
        bind,
        enforce,
        per_user_tool,
        run_config,
        secret,
        shared_agent,
    )

    await seed(db)
    agent = await shared_agent(db, mode=mode)
    tool = await per_user_tool(db, agent)
    owner = await secret(db, OWNER, "owner-material")
    viewer = await secret(db, CALLER, "caller-material")
    owner.name = "Agent owner's private label"
    await bind(db, OWNER, "tool", tool.id, owner)
    viewer.name = "My account"
    await bind(db, CALLER, "tool", tool.id, viewer)
    [config] = await run_config(
        db,
        agent,
        enforce(
            (f"user:{CALLER}", "can_run", f"agent:{agent.id}"),
            (f"user:{CALLER}", "can_use", f"tool:{tool.id}"),
        ),
    )
    ctx = ToolCallContext.from_config(config)
    executor = Delivery()
    executor.kind = "http"
    executor.descriptor = replace(
        executor.descriptor,
        executor=executor.kind,
        resource_key=f"tool:{tool.id}",
        source_name=tool.definition_key,
        account_kind="per_user",
    )
    approval = await Gateway(executor, timeout_seconds=30).prepare(
        ctx, "call", executor.descriptor.call_name, {}
    )
    assert isinstance(approval, (Allow, NeedsApproval)), approval
    assert ctx.user_id == str(CALLER)
    assert tool.tenant_id
    scope = Subject(tool.tenant_id, tool.org_id, CALLER).with_account(ctx)
    target, policy = await current_target(db, scope, executor.descriptor.resource_key, {})
    assert policy and not policy.blocked and not target.connection_changed(ctx)
    assert target.connection_ref == str(owner.id if mode == "fixed" else viewer.id)
    assert owner.name not in str(target.display())
    if mode == "fixed":
        agent.identity_mode = "per_user"
        await db.commit()
        _, policy = await current_target(db, scope, executor.descriptor.resource_key, {})
        assert policy is None
    else:
        assert target.account_label == viewer.name


async def test_preapproved_dispatches_still_share_the_minute_limit(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, call, run = await _setup(db, ask=False)
    policy, _ = limit_one_call(db, run, monkeypatch)
    policy.preapprove_tier3 = True
    policy.preapproved_fingerprint = builtin_tier(call.descriptor.call_name).tool_fingerprint
    await db.commit()
    executor = Delivery()
    gateway = Gateway(executor, timeout_seconds=30)
    assert (await gateway.execute(ctx, call)).outcome == "success"
    other = replace(call, call_id="other")
    assert (await gateway.execute(ctx, other)).reason == "tool_rate_limited"
    assert executor.sent == [call.call_id]
    assert await db.get(ConversationRunToolReceipt, (run.id, other.call_id)) is None


@pytest.mark.parametrize("edited", [False, True])
async def test_a_full_minute_preserves_the_approval_for_a_later_dispatch(
    db: AsyncSession, edited: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, call, run = await _setup(db, edited=edited)
    _, clock = limit_one_call(db, run, monkeypatch)
    db.add(
        ToolCallWindow(
            tenant_id=run.tenant_id,
            user_id=run.user_id,
            resource_key=call.descriptor.resource_key,
            minute=clock.now.return_value,
            calls=1,
        )
    )
    await db.commit()
    executor = Delivery()
    gateway = Gateway(executor, timeout_seconds=30)
    blocked = await gateway.execute(ctx, call)
    assert blocked.outcome == "refused" and blocked.reason == "tool_rate_limited"
    assert not blocked.may_have_run and not executor.sent
    grant = (await db.scalars(select(ApprovalGrant).filter_by(tool_call_id=call.call_id))).one()
    assert grant.status == ("edited" if edited else "approved")
    assert grant.consumed_at is None and grant.consumed_run_id is None
    assert await db.get(ConversationRunToolReceipt, (run.id, call.call_id)) is None

    clock.now.return_value += timedelta(minutes=1)
    assert (await gateway.execute(ctx, call)).outcome == "success"
    assert executor.sent == [call.call_id]
    await db.refresh(grant)
    assert grant.status == "consumed" and grant.consumed_run_id == run.id
    receipt = await db.get_one(ConversationRunToolReceipt, (run.id, call.call_id))
    assert receipt.outcome == "success" and receipt.approval_grant_id == grant.id


@pytest.mark.parametrize("limited", [False, True])
@pytest.mark.parametrize("edited", [False, True])
async def test_receipt_storage_failure_preserves_the_decision_until_dispatch_recovers(
    db: AsyncSession,
    edited: bool,
    limited: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import event

    ctx, call, run = await _setup(db, edited=edited)
    if limited:
        limit_one_call(db, run, monkeypatch)
        await db.commit()
    executor = Delivery()
    gateway = Gateway(executor, timeout_seconds=30)

    def reject_receipt(_mapper: Any, _connection: Any, row: ConversationRunToolReceipt) -> None:
        if row.run_id == run.id:
            raise RuntimeError("receipt storage unavailable")

    event.listen(ConversationRunToolReceipt, "before_insert", reject_receipt)
    try:
        blocked = await gateway.execute(ctx, call)
    finally:
        event.remove(ConversationRunToolReceipt, "before_insert", reject_receipt)
    assert blocked.reason == "availability_unknown"
    assert not executor.sent
    assert await db.scalar(select(ToolCallWindow.calls)) is None
    grant = (await db.scalars(select(ApprovalGrant).filter_by(tool_call_id=call.call_id))).one()
    assert grant.status == ("edited" if edited else "approved")
    assert grant.consumed_at is None and grant.consumed_run_id is None
    assert await db.get(ConversationRunToolReceipt, (run.id, call.call_id)) is None
    assert (await gateway.execute(ctx, call)).outcome == "success"
    assert (await gateway.execute(ctx, call)).outcome == "refused"
    assert executor.sent == [call.call_id]
    await db.refresh(grant)
    receipt = await db.get_one(ConversationRunToolReceipt, (run.id, call.call_id))
    assert grant.status == "consumed" and grant.consumed_run_id == run.id
    assert receipt.outcome == "success" and receipt.approval_grant_id == grant.id


async def test_retired_approval_flag_preserves_a_rejection_when_resuming(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import Settings

    monkeypatch.setenv("APPROVAL_GRANTS_ENFORCED", "false")
    assert not hasattr(Settings(), "approval_grants_enforced")
    ctx, call, resumed = await _setup(db, rejected=True)
    executor = Delivery()
    outcome = await Gateway(executor, timeout_seconds=30).execute(ctx, call)
    assert outcome.outcome == "refused" and not executor.sent
    grant = await db.scalar(select(ApprovalGrant))
    assert grant is not None and grant.status == "rejected" and grant.consumed_at is None
    assert await db.get(ConversationRunToolReceipt, (resumed.id, call.call_id)) is None
