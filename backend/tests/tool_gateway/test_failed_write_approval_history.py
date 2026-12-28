"""A consumed decision and a confirmed effect are distinct facts in a private chat."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from langchain.tools import ToolRuntime
from langchain_core.messages import AIMessage, ToolCall, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.ag_ui_v1_issuance import public_tool_result_id
from app.agent_runtime.ag_ui_visibility import ChildVisibility
from app.agent_runtime.recovery_tool_middleware import RecoveryToolMiddleware
from app.agent_runtime.run_error_codes import run_error_code
from app.approvals import service as approvals
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.chat_recovery.receipts import ToolRecoveryBlocked
from app.config import settings
from app.conversation_gate.approval_ids import ApprovalIssuance
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.snapshot import protect_snapshot
from app.exceptions import AppError
from app.models import (
    ApprovalGrant,
    ApprovalRequest,
    Conversation,
    ConversationRun,
    ConversationRunToolReceipt,
    Tenant,
)
from app.models.execution_contract import ExecutionRequest, Participant
from app.schemas.ag_ui_snapshot import AgUiApprovalDecision, AgUiSnapshot
from app.security import key_provider
from app.services.ag_ui_snapshot_approval_decisions import snapshot_approval_decisions
from app.services.ag_ui_snapshot_history import SnapshotHistory
from app.services.execution_contract.identity import Scope
from app.tool_gateway.contracts import PreparedCall, ToolCallContext
from app.tool_gateway.executors.http import HttpExecutor
from app.tool_gateway.gateway import Gateway
from app.tool_gateway.langchain import GatewayTool
from tests.authz.d04_support import add_tool
from tests.authz.g03_support import seed_conversation
from tests.authz.unit_scope_fixture import unit_context
from tests.test_ag_ui_snapshot_approval_decisions import RESUME, SOURCE, Transcript
from tests.test_conversation_run_message_links import _seed_conversation
from tests.tool_gateway.test_grant_dispatch import Delivery, _setup


@dataclass
class History:
    db: AsyncSession
    conversation: Conversation
    observed: Transcript
    grant: ApprovalGrant
    receipt: ConversationRunToolReceipt
    gateway: Gateway
    ctx: ToolCallContext
    call: PreparedCall
    received: list[int]
    proofs: dict[str, ApprovalIssuance] = field(default_factory=dict)
    owners: dict[str, str | None] = field(default_factory=lambda: {"card": None})

    async def read(
        self,
        *,
        conversation: Conversation | None = None,
        context: OrgContext | None = None,
        other_branch: bool = False,
    ) -> list[AgUiApprovalDecision]:
        parent, run = self.observed.parent, self.observed.resumed
        return await snapshot_approval_decisions(
            self.db,
            conversation=conversation or self.conversation,
            context=context or unit_context(self.conversation.user_id),
            history=SnapshotHistory(
                None,
                (),
                "checkpoint",
                other_branch_run_ids=frozenset({run.id}) if other_branch else frozenset(),
            ),
            merged=self.observed.merged,
            runs={parent.id: parent, run.id: run},
            public_run_ids={parent.id: SOURCE, run.id: RESUME},
            visibility={parent.id: ChildVisibility(False, frozenset(), frozenset())},
            continuations={run.id: tuple(self.observed.continuations)},
            interrupt_owners={parent.id: self.owners},
            issuances=self.proofs,
        )


async def _protected_send(
    db: AsyncSession,
    run: ConversationRun,
    gateway: Gateway,
    ctx: ToolCallContext,
    call: PreparedCall,
) -> None:
    assert run.tenant_id and run.org_id and run.parent_run_id
    scope = Scope(run.tenant_id, run.org_id)
    request = ExecutionRequest(
        **scope.columns(),
        conversation_id=run.conversation_id,
        root_run_id=run.parent_run_id,
        source_kind="chat",
        source_id=str(uuid4()),
        revision=1,
        accept_key="a" * 64,
        caller_user_id=run.user_id,
        target_id=run.conversation_id,
        input_digest="b" * 64,
        digest_key_version="v1",
        config_digest="c" * 64,
        timezone="UTC",
        deadline=datetime.now(UTC) + timedelta(days=1),
        state="running",
    )
    db.add(request)
    await db.flush()
    db.add(
        Participant(
            **scope.columns(),
            request_id=request.request_id,
            run_id=run.id,
            path_id=uuid4(),
            caller_user_id=run.user_id,
            actor_agent_id=run.agent_id,
            run_source="CHAT",
            invoker_type="user",
            resource_owner_user_id=run.user_id,
            on_behalf_of_user_id=run.user_id,
            credential_subject_user_id=run.user_id,
            billing_scope="caller",
            policy_version="1",
        )
    )
    run.runtime_policy_version = 1
    run.metadata_json = {"ag_ui_projection_version": "1"}
    run.owner_generation = 0
    run.execution_contract_version = 1
    fence = claim_run_owner(run, "approval-worker")
    await db.commit()
    tool = GatewayTool(call.descriptor, gateway, ctx)
    action = ToolCall(name=tool.name, args=dict(call.arguments), id=call.call_id, type="tool_call")
    state = {"messages": [AIMessage(id="proposal", content="", tool_calls=[action])]}
    runtime = ToolRuntime(
        state=state,
        context=None,
        config={},
        stream_writer=lambda _: None,
        tool_call_id=call.call_id,
        store=None,
    )
    invocation = ToolCallRequest(tool_call=action, tool=tool, state=state, runtime=runtime)

    async def deliver(value: ToolCallRequest) -> ToolMessage:
        result = await tool.ainvoke(value.tool_call)
        assert isinstance(result, ToolMessage)
        return result

    with run_fence_scope(fence):
        await RecoveryToolMiddleware().awrap_tool_call(invocation, deliver)


async def _lost_write(
    db: AsyncSession, *, edited: bool = False, protected: bool = False
) -> tuple[History, AgUiApprovalDecision]:
    conversation = await seed_conversation(db)
    tool = await add_tool(db, name="send_note")
    tool.parameters = {"method": "POST", "url": "https://example.invalid/post"}
    await db.commit()
    descriptor = replace(
        Delivery.descriptor,
        executor="http",
        source_name=tool.definition_key,
        resource_key=f"tool:{tool.id}",
    )
    ctx, call, run = await _setup(db, conversation=conversation, tool=descriptor, edited=edited)
    assert run.parent_run_id
    parent = await db.get_one(ConversationRun, run.parent_run_id)
    parent.invoker_type = run.invoker_type = "user"
    parent.interrupt_id = run.interrupt_id = "card"
    await db.commit()
    received: list[int] = []

    async def post(count: int) -> None:
        received.append(count)
        raise httpx.RemoteProtocolError("private-detail")

    gateway = Gateway(HttpExecutor(descriptor, post), timeout_seconds=30)
    send = _protected_send(db, run, gateway, ctx, call) if protected else gateway.execute(ctx, call)
    with pytest.raises(ToolRecoveryBlocked) as blocked:
        await send
    await db.refresh(run)
    assert received == [2 if edited else 1]
    code = run_error_code(blocked.value, "unexpected")
    assert code == "recovery_effect_unconfirmed"
    grant = (
        await db.scalars(select(ApprovalGrant).execution_options(populate_existing=True))
    ).one()
    receipt = await db.get_one(ConversationRunToolReceipt, (run.id, call.call_id))
    assert grant.status == "consumed" and grant.consumed_run_id == run.id
    assert receipt.status == "started" and receipt.outcome == "unknown"
    assert receipt.approval_grant_id == grant.id and receipt.tool_call_id == grant.tool_call_id
    assert (receipt.arguments_sha256 != grant.args_digest) is protected

    observed = Transcript(parent, run)
    card = await db.get_one(ApprovalRequest, grant.approval_request_id)
    shown = card.actions[0]["args"]
    assert shown == {"count": 1}
    call_id = observed.issuer("proposal", shown, name=descriptor.call_name, raw=call.call_id)
    history = History(db, conversation, observed, grant, receipt, gateway, ctx, call, received)
    [initial] = await history.read()
    assert observed.merged.message_links[0].unconfirmed_effect is None
    assert initial.tool_call_id == call_id
    assert initial.decision == ("edit" if edited else "approve")
    run.status, run.error_code, run.is_active = "failed", code, False
    await db.commit()
    return history, initial


@pytest.mark.parametrize("edited", [False, True], ids=["approved", "edited"])
@pytest.mark.parametrize("protected", [False, True], ids=["lease", "protected"])
async def test_only_the_recorded_choice_survives_an_unanswered_write(
    db: AsyncSession, edited: bool, protected: bool
) -> None:
    history, initial = await _lost_write(db, edited=edited, protected=protected)
    scene = history.observed
    scene.issuer("earlier", {"topic": "notes"}, name="read_notes", raw="other")
    assert await history.read() == [initial]
    issuer, earlier = scene.merged.message_links
    assert issuer.message_id == initial.message_id and issuer.unconfirmed_effect is True
    assert earlier.unconfirmed_effect is None
    call_id = initial.tool_call_id
    assert history.proofs[call_id].resumed_run is None
    if protected:
        metadata = scene.resumed.metadata_json
        assert metadata and metadata["ag_ui_projection_version"] == "1"
        [proof] = metadata["approval_receipt_proofs_v1"]
        assert re.fullmatch("[a-f0-9]{64}", proof)
        assert proof not in (history.receipt.arguments_sha256, history.grant.args_digest)
    assert (await history.gateway.execute(history.ctx, history.call)).outcome == "refused"
    assert history.received == [2 if edited else 1]
    await db.refresh(history.grant)
    assert history.grant.status == "consumed" and history.grant.consumed_run_id == scene.resumed.id
    assert await history.read() == [initial]
    notice = "요청이 처리됐을 수 있습니다. 다시 보내기 전에 결과를 확인해 주세요."
    mid = public_tool_result_id(call_id)
    resumed = str(scene.resumed.id)
    snapshot = AgUiSnapshot.model_validate(
        {
            "thread_id": scene.thread,
            "messages": [
                *scene.merged.messages,
                {
                    "id": mid,
                    "role": "tool",
                    "toolCallId": call_id,
                    "content": notice,
                    "metadata": {
                        "moldy": {
                            "isError": True,
                            "writeFailure": "timeout",
                            "raw": "private-detail",
                        }
                    },
                },
            ],
            "message_links": [
                *scene.merged.message_links,
                {
                    "message_id": mid,
                    "physical_run_id": resumed,
                    "run_id": RESUME,
                    "parent_message_id": "proposal",
                },
            ],
            "approval_decisions": [initial],
        }
    )
    assert scene.parent.tenant_id
    for shared in (False, True):
        projection = await protect_snapshot(
            snapshot,
            GatePolicy(scene.parent.tenant_id, "enforce", surface=None if shared else "web_chat"),
            verified_server_ids={scene.thread, str(scene.parent.id), resumed},
            approval_issuances=history.proofs,
        )
        assert projection.approval_decisions == ([] if shared else [initial])
        proposal = next(m for m in projection.message_links if m.message_id == initial.message_id)
        assert proposal.unconfirmed_effect is (None if shared else True)
        assert not any(item.role == "tool" for item in projection.messages)
        assert "private-detail" not in projection.model_dump_json()
        assert "approval_receipt_proofs_v1" not in projection.model_dump_json()


@pytest.mark.parametrize("protected", [False, True], ids=["lease", "protected"])
@pytest.mark.parametrize(
    "case",
    [
        "ordinary",
        "stale",
        "canceled",
        "active",
        "unconsumed",
        "missing_receipt",
        "no_grant_link",
        "foreign_run",
        "another_call",
        "changed_target",
        "other_arguments",
        "read",
        "completed",
        "answered",
        "has_result",
        "no_issuer",
        "other_org",
        "other_tenant",
        "other_subject",
        "different_resume_call",
        "other_card",
        "different_dispatch",
    ],
)
async def test_unproved_choices_do_not_survive_a_failed_resume(
    db: AsyncSession, case: str, protected: bool
) -> None:
    history, _ = await _lost_write(db, protected=protected)
    grant, receipt = history.grant, history.receipt
    run, parent = history.observed.resumed, history.observed.parent
    if case in {"stale", "canceled"}:
        run.status = case
    elif case == "ordinary":
        run.error_code = "ordinary_failure"
    elif case == "active":
        run.is_active = True
    elif case == "unconsumed":
        grant.status, grant.consumed_at, grant.consumed_run_id = "approved", None, None
    elif case == "missing_receipt":
        await db.delete(receipt)
    elif case == "no_grant_link":
        receipt.approval_grant_id = None
    elif case == "foreign_run":
        grant.consumed_run_id = parent.id
    elif case == "another_call":
        receipt.tool_call_id = "different-call"
    elif case == "changed_target":
        receipt.resource_key = "tool:another"
    elif case == "other_arguments":
        receipt.arguments_sha256 = approvals.digest({"count": 3})
    elif case == "read":
        receipt.effect_kind = "read"
    elif case == "completed":
        receipt.status = "completed"
    elif case == "answered":
        receipt.outcome = "tool_error"
    elif case == "has_result":
        receipt.result_json = {"content": "private-detail"}
    elif case == "no_issuer":
        history.owners.clear()
    elif case == "other_org":
        grant.org_id = uuid4()
    elif case == "other_tenant":
        tenant = Tenant(name="another", slug="approval-ledger", secrets_namespace="another")
        db.add(tenant)
        await db.flush()
        grant.tenant_id = tenant.id
    elif case == "other_subject":
        _, other = await _seed_conversation(db, user_id=uuid4(), email="subject@example.test")
        grant.subject_user_id = other.user_id
    elif case == "different_resume_call":
        grant.tool_call_id = receipt.tool_call_id = "another-call"
    elif case == "other_card":
        card = await db.get_one(ApprovalRequest, grant.approval_request_id)
        card.interrupt_id = "different-card"
    else:
        assert case == "different_dispatch"
        run.run_source, run.invoker_type = "API", "api"
    await db.commit()
    assert await history.read() == []
    assert history.observed.merged.message_links[0].unconfirmed_effect is None
    assert not history.proofs


@pytest.mark.parametrize("case", ["legacy", "malformed", "substituted", "grant", "equal"])
async def test_protected_history_requires_the_original_binding(db: AsyncSession, case: str) -> None:
    history, initial = await _lost_write(db, edited=True, protected=True)
    run = history.observed.resumed
    assert await history.read() == [initial]
    if case == "legacy":
        run.metadata_json = None
    elif case == "malformed":
        run.metadata_json = {"approval_receipt_proofs_v1": [None, "한" * 64]}
    elif case == "substituted":
        run.metadata_json = {"approval_receipt_proofs_v1": [history.receipt.arguments_sha256]}
    elif case == "grant":
        history.grant.args_digest = approvals.digest({"count": 1})
    else:
        history.receipt.arguments_sha256 = history.grant.args_digest
    await db.commit()
    assert await history.read() == []
    assert not history.proofs
    assert history.received == [2]


async def test_key_rotation_keeps_only_verifiable_approval_history(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    history, initial = await _lost_write(db, protected=True)
    active = secrets.token_hex(32)
    original = settings.encryption_keys
    try:
        monkeypatch.setattr(settings, "encryption_keys", f"{active},{original}")
        key_provider.reset_cache()
        assert await history.read() == [initial]
        monkeypatch.setattr(settings, "encryption_keys", active)
        key_provider.reset_cache()
        assert await history.read() == []
        assert not history.proofs
    finally:
        key_provider.reset_cache()


@pytest.mark.parametrize("protected", [False, True], ids=["lease", "protected"])
async def test_the_consumed_choice_never_crosses_the_selected_branch_or_scope(
    db: AsyncSession,
    protected: bool,
) -> None:
    history, initial = await _lost_write(db, protected=protected)
    assert await history.read() == [initial]
    other_thread = await seed_conversation(db)
    _, other_user = await _seed_conversation(db, user_id=uuid4(), email="elsewhere@example.test")
    await db.commit()
    assert await history.read(conversation=other_thread) == []
    assert await history.read(other_branch=True) == []
    owner = unit_context(history.conversation.user_id)
    for context in (
        unit_context(other_user.user_id),
        replace(owner, org_id=uuid4()),
        replace(owner, tenant_id=uuid4()),
    ):
        with pytest.raises(AppError) as denied:
            await history.read(context=context)
        assert denied.value.status == 404
        assert not history.proofs
    assert await history.read() == [initial]


@pytest.mark.parametrize("protected", [False, True], ids=["lease", "protected"])
async def test_only_the_card_bound_to_the_actual_dispatch_is_restored(
    db: AsyncSession, protected: bool
) -> None:
    history, initial = await _lost_write(db, protected=protected)
    scene = history.observed
    other = "other-call"
    name = history.call.descriptor.call_name
    history.owners["other-card"] = None
    [card] = await approvals.record_pending(
        db,
        scene.parent,
        [
            approvals.PendingInterrupt(
                "other-card",
                {
                    "action_requests": [
                        {"name": name, "tool_call_id": other, "args": {"count": 1}}
                    ],
                    "review_configs": [
                        {"action_name": name, "allowed_decisions": ["approve", "reject"]}
                    ],
                },
            )
        ],
        origin=approvals.RunOrigin(agent_name="Research", source="chat"),
    )
    await approvals.claim(
        db,
        approvals.Claim(
            run_id=scene.parent.id,
            decisions={"other-card": ["approve"]},
            channel="chat",
            actor_id=scene.parent.user_id,
            resumed_run_id=scene.resumed.id,
        ),
    )
    await db.commit()
    shown = card.actions[0]["args"]
    assert shown == {"count": 1}
    scene.issuer("second", shown, name=name, raw=other)
    other_grant = await db.scalar(select(ApprovalGrant).filter_by(approval_request_id=card.id))
    assert other_grant and other_grant.status == "approved" and not other_grant.consumed_at
    assert await history.read() == [initial]
    assert set(history.proofs) == {initial.tool_call_id}
    assert history.received == [1]
