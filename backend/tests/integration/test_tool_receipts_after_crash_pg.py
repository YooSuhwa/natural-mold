"""A worker can die after sending an MCP write but before storing a reply."""

import asyncio
import os
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from langgraph.prebuilt.tool_node import ToolCallRequest
from sqlalchemy import delete, select
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.agent_runtime.recovery_tool_middleware import RecoveryToolMiddleware
from app.approvals import recording, service
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import RunFence, claim_run_owner, run_fence_scope
from app.chat_recovery.receipts import ToolRecoveryBlocked
from app.mcp import review
from app.models import (
    ApprovalGrant,
    ApprovalRequest,
    ConversationRun,
    ConversationRunToolReceipt,
    McpServer,
    McpTool,
    ResourcePolicy,
)
from app.models.conversation_run import utc_now_naive
from app.services import conversation_run_service
from app.tool_gateway.approval_targets import Subject, current_target
from app.tool_gateway.contracts import (
    ExecutorKind,
    PreparedCall,
    ToolCallContext,
    ToolDescriptor,
    ToolResult,
)
from app.tool_gateway.gateway import Gateway
from app.tool_gateway.langchain import GatewayTool
from app.tools.risk import ToolRiskLevel, ToolRiskMetadata
from app.tools.tiers import mcp_tier
from tests.integration._chat_recovery import save_model_boundary, stale_chat
from tests.integration.app_process import APP_PROCESSES
from tests.test_chat_recovery_tool_receipts import CALL_ID, request

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_EXIT_AFTER_SEND = 73
_ARGUMENTS = {"text": "example"}


class PendingMcp:
    kind: ExecutorKind = "mcp"

    def __init__(self, descriptor: ToolDescriptor, lost_worker: bool) -> None:
        self.tool = descriptor
        self.lost_worker = lost_worker
        self.sent: list[str] = []

    async def describe(self, ctx: ToolCallContext) -> Sequence[ToolDescriptor]:
        return (self.tool,)

    async def invoke(
        self, ctx: ToolCallContext, call: PreparedCall, account: Any, *, deadline: float
    ) -> ToolResult:
        self.sent.append(call.call_id)
        if self.lost_worker:
            raise asyncio.CancelledError
        return ToolResult("unknown", "remote response missing", may_have_run=True)


def _bind_sessions(
    monkeypatch: pytest.MonkeyPatch, sessions: async_sessionmaker[AsyncSession]
) -> None:
    monkeypatch.setattr("app.database.async_session", sessions)
    monkeypatch.setattr("app.chat_recovery.fence.async_session", sessions)
    monkeypatch.setattr("app.approvals.emergency.async_session", sessions)


async def _register_mcp(db: AsyncSession, ctx: OrgContext, *, preapprove: bool) -> ToolDescriptor:
    server = McpServer(
        tenant_id=ctx.tenant_id,
        org_id=ctx.org_id,
        user_id=ctx.user_id,
        name="test",
        transport="streamable_http",
        url="https://mcp.example.test/rpc",
    )
    db.add(server)
    await db.flush()
    tool = McpTool(server_id=server.id, name="send_note", input_schema={"type": "object"})
    tool.approved_fingerprint = review.fingerprint(
        tool.name, review.Definition.from_row(tool), server.url
    )
    db.add(tool)
    await db.flush()
    key = f"mcp:{tool.id}"
    if preapprove:
        db.add(
            ResourcePolicy(
                tenant_id=ctx.tenant_id,
                resource_key=key,
                preapprove_tier3=True,
                preapproved_fingerprint=mcp_tier(tool, server).tool_fingerprint,
            )
        )
    await db.commit()
    return ToolDescriptor(
        key,
        "mcp",
        "send_note",
        (),
        "send_note",
        "Send a note",
        {"type": "object"},
        "a" * 64,
        "d" * 64,
        ToolRiskMetadata(ToolRiskLevel.EXTERNAL_MUTATION, requires_approval=True),
        "none",
    )


async def _invoke(fence: RunFence, executor: PendingMcp) -> None:
    gateway = GatewayTool(executor.tool, Gateway(executor, timeout_seconds=30), ToolCallContext())
    middleware = RecoveryToolMiddleware()
    call = request(gateway, **_ARGUMENTS)

    async def send(req: ToolCallRequest) -> Any:
        return await gateway.ainvoke(req.tool_call)

    with run_fence_scope(fence):
        await middleware.awrap_tool_call(call, send)


@pytest.mark.parametrize("lost_worker", [True, False])
async def test_unconfirmed_mcp_write_is_never_dispatched_by_a_replacement(
    monkeypatch: pytest.MonkeyPatch, lost_worker: bool
) -> None:
    async with stale_chat(monkeypatch) as dead:
        _bind_sessions(monkeypatch, dead.sessions)
        await save_model_boundary(dead.fence)
        async with dead.sessions() as db:
            definition = await _register_mcp(db, dead.fence.tenant, preapprove=True)
        executor = PendingMcp(definition, lost_worker)
        with pytest.raises(asyncio.CancelledError if lost_worker else ToolRecoveryBlocked):
            await _invoke(dead.fence, executor)
        with pytest.raises(ToolRecoveryBlocked, match="recovery_effect_unconfirmed"):
            await _invoke(dead.fence, executor)
        async with dead.sessions() as db:
            row = await db.get_one(ConversationRunToolReceipt, (dead.fence.run_id, CALL_ID))
            assert (row.resource_key, row.status, row.outcome) == (
                definition.resource_key,
                "started",
                "unknown",
            )
        assert await dead.sweep("replacement") == 0
        async with dead.sessions() as db:
            run = await db.get_one(ConversationRun, dead.fence.run_id)
            assert (run.status, run.error_code) == ("failed", "recovery_effect_unconfirmed")
        assert executor.sent == [CALL_ID]


async def _approve(
    db: AsyncSession, parent: RunFence, tool: ToolDescriptor
) -> tuple[RunFence, UUID]:
    ctx = parent.tenant
    target, policy = await current_target(
        db,
        Subject(ctx.tenant_id, ctx.org_id, ctx.user_id),
        tool.resource_key,
        _ARGUMENTS,
        definition=tool.definition_fingerprint,
        destination=tool.destination_fingerprint,
    )
    assert policy and policy.requires_approval and target.risk_tier == 3
    item = service.PendingInterrupt(
        "send-note",
        {
            "action_requests": [
                {"name": tool.call_name, "tool_call_id": CALL_ID, "args": _ARGUMENTS}
            ],
            "review_configs": [
                {
                    "action_name": tool.call_name,
                    "allowed_decisions": ["approve", "reject"],
                    "approval_target": target.identity(),
                }
            ],
        },
    )
    asked = await db.get_one(ConversationRun, parent.run_id, with_for_update=True)
    assert asked.agent_id
    await conversation_run_service.transition_run(
        db, asked, "interrupted", interrupt_id=item.interrupt_id
    )
    await db.commit()
    [card] = await service.record_pending(
        db, asked, [item], origin=service.RunOrigin(agent_name="Agent")
    )
    await db.commit()
    resumed = await conversation_run_service.create_run(
        db,
        conversation_id=parent.conversation_id,
        agent_id=asked.agent_id,
        context=ctx,
        source="resume",
        input_preview=None,
        parent_run_id=parent.run_id,
        interrupt_id=item.interrupt_id,
    )
    await recording.claim_resume(
        db,
        parent_run_id=parent.run_id,
        actor_id=ctx.user_id,
        responses={item.interrupt_id: {"decisions": [{"type": "approve"}]}},
        resumed_run_id=resumed.id,
    )
    grant = (await db.scalars(select(ApprovalGrant).filter_by(approval_request_id=card.id))).one()
    assert grant.status == "approved" and grant.consumed_at is None
    await conversation_run_service.transition_run(
        db, resumed, "running", worker_instance_id="sender"
    )
    fence = claim_run_owner(resumed, "sender")
    await db.commit()
    return fence, grant.id


def _worker(url: URL, fence: RunFence, tool: ToolDescriptor, sent: Path) -> None:
    class ExitingMcp(PendingMcp):
        async def invoke(
            self, ctx: ToolCallContext, call: PreparedCall, account: Any, *, deadline: float
        ) -> ToolResult:
            assert call.arguments == _ARGUMENTS
            await asyncio.to_thread(
                sent.write_text, f"{os.getpid()} {call.call_id} {call.descriptor.resource_key}"
            )
            os._exit(_EXIT_AFTER_SEND)

    async def dispatch() -> None:
        assert (url.database or "").startswith("moldy_pg_lane_")
        engine = create_async_engine(url)
        try:
            with pytest.MonkeyPatch.context() as patch:
                _bind_sessions(patch, async_sessionmaker(engine, expire_on_commit=False))
                await _invoke(fence, ExitingMcp(tool, lost_worker=True))
        finally:
            await engine.dispose()

    asyncio.run(dispatch())


async def _sent_without_reply(url: URL, fence: RunFence, tool: ToolDescriptor, sent: Path) -> None:
    worker = APP_PROCESSES.Process(target=_worker, args=(url, fence, tool, sent))
    await asyncio.to_thread(worker.start)
    try:
        await asyncio.to_thread(worker.join, 120)
        assert worker.exitcode == _EXIT_AFTER_SEND
        record = await asyncio.to_thread(sent.read_text)
        assert record == f"{worker.pid} {CALL_ID} {tool.resource_key}"
    finally:
        if worker.is_alive():
            worker.kill()
            await asyncio.to_thread(worker.join, 30)
        worker.close()


async def _journal(
    db: AsyncSession, fence: RunFence, tool: ToolDescriptor, grant_id: UUID
) -> tuple[datetime, str, datetime]:
    receipt = await db.get_one(ConversationRunToolReceipt, (fence.run_id, CALL_ID))
    assert receipt.resource_key == tool.resource_key and receipt.approval_grant_id == grant_id
    assert receipt.owner_generation == fence.generation
    assert (receipt.effect_kind, receipt.status, receipt.outcome) == (
        "external_write",
        "started",
        "unknown",
    )
    assert receipt.result_json is None
    grant = await db.get_one(ApprovalGrant, grant_id)
    assert grant.status == "consumed" and grant.consumed_run_id == fence.run_id
    assert grant.consumed_at and grant.tool_call_id == CALL_ID
    assert grant.resource_key == tool.resource_key
    assert grant.args_digest == service.digest(_ARGUMENTS)
    card = await db.get_one(ApprovalRequest, grant.approval_request_id)
    assert card.status == "approved" and card.resumed_run_id == fence.run_id
    return receipt.created_at, receipt.arguments_sha256, grant.consumed_at


async def test_approved_mcp_write_survives_process_exit_without_resending(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with stale_chat(monkeypatch) as dead:
        _bind_sessions(monkeypatch, dead.sessions)
        async with dead.sessions() as db:
            assert isinstance(db.bind, AsyncEngine)
            url = db.bind.url
            tool = await _register_mcp(db, dead.fence.tenant, preapprove=False)
            fence, grant_id = await _approve(db, dead.fence, tool)
        try:
            await _sent_without_reply(url, fence, tool, tmp_path / "sent")
            async with dead.sessions() as db:
                before = await _journal(db, fence, tool, grant_id)
                run = await db.get_one(ConversationRun, fence.run_id, with_for_update=True)
                assert run.is_active and run.status == "running"
                run.heartbeat_at = utc_now_naive() - timedelta(hours=1)
                await db.commit()
            replacement = PendingMcp(tool, lost_worker=False)
            with pytest.raises(ToolRecoveryBlocked, match="recovery_effect_unconfirmed"):
                await _invoke(fence, replacement)
            assert not replacement.sent
            assert await dead.sweep("replacement") == 0
            async with dead.sessions() as db:
                run = await db.get_one(ConversationRun, fence.run_id)
                assert not run.is_active and run.status == "failed"
                assert run.error_code == "recovery_effect_unconfirmed"
                assert await _journal(db, fence, tool, grant_id) == before
        finally:
            async with dead.sessions() as db:
                await db.execute(delete(ConversationRun).where(ConversationRun.id == fence.run_id))
                await db.commit()
