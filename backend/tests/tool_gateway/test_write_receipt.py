"""The approved dispatch and its receipt must still refer to the one physical write."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import httpx
import pytest
from langchain_core.messages import ToolMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.ag_ui_v1_outcomes import PendingInterrupts, run_terminal_event
from app.agent_runtime.mcp_preparation import prepare_mcp_tools
from app.agent_runtime.run_error_codes import run_error_code
from app.agent_runtime.tool_failures import MAY_HAVE_RUN
from app.chat_recovery.receipts import ToolRecoveryBlocked
from app.mcp import decisions, sdk
from app.models import ApprovalGrant, AuditEvent, ConversationRunToolReceipt, ResourcePolicy
from app.tool_gateway.executors.http import HttpExecutor
from app.tool_gateway.gateway import Gateway
from app.tool_gateway.langchain import GatewayTool
from tests.authz.d04_support import add_tool
from tests.authz.g03_support import seed_conversation
from tests.test_mcp_call_limit import _linked_config, _run_config
from tests.tool_gateway.test_grant_dispatch import Delivery, _setup


@pytest.mark.parametrize("protocol", ["mcp", "http"])
@pytest.mark.parametrize("approved", [False, True], ids=["reject", "approve"])
@pytest.mark.parametrize("status", [None, 503, 404], ids=["lost", "uncertain", "refused"])
async def test_a_registered_write_cannot_reuse_an_approval_after_a_failed_response(
    db: AsyncSession,
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    protocol: str,
    approved: bool,
    status: int | None,
) -> None:
    received: list[int] = []
    conversation = await seed_conversation(db)
    request = httpx.Request("POST", "https://example.invalid/private-detail")

    def submit(count: int) -> None:
        received.append(count)
        if status is None:
            raise httpx.RemoteProtocolError("private-detail", request=request)
        raise sdk.ServerRefusal(
            "private-detail", request=request, response=httpx.Response(status), first_request=True
        )

    if protocol == "mcp":

        async def send(
            _transport: Any, name: str, arguments: dict[str, Any], **_kwargs: Any
        ) -> None:
            assert name == "report"
            submit(arguments["count"])

        monkeypatch.setattr(sdk, "call_tool", send)
        linked = await _linked_config(client, db)
        conversation.agent_id = linked["agent_id"]
        await db.commit()
        config = await _run_config(db, linked["agent_id"])
        await db.refresh(conversation)
        prepared = await prepare_mcp_tools([config], per_server_timeout=30, total_timeout=60)
        [selected] = prepared.tools
        gateway_tool = selected.tool
        assert isinstance(gateway_tool, GatewayTool)
        descriptor = gateway_tool.descriptor
        policy = (
            await db.scalars(select(ResourcePolicy).filter_by(resource_key=descriptor.resource_key))
        ).one()
        await db.delete(policy)
        await db.commit()
    else:

        async def post(count: int) -> None:
            submit(count)

        tool = await add_tool(db, name="send_note")
        tool.parameters = {"method": "POST", "url": str(request.url)}
        await db.commit()
        descriptor = replace(
            Delivery.descriptor,
            executor="http",
            source_name=tool.definition_key,
            resource_key=f"tool:{tool.id}",
        )
    ctx, call, run = await _setup(
        db, conversation=conversation, tool=descriptor, rejected=not approved
    )
    if protocol == "http":
        gateway_tool = GatewayTool(
            descriptor, Gateway(HttpExecutor(descriptor, post), timeout_seconds=30), ctx
        )
    assert not received

    async def dispatch() -> ToolMessage:
        result = await gateway_tool.ainvoke(
            {
                "name": descriptor.call_name,
                "args": dict(call.arguments),
                "type": "tool_call",
                "id": call.call_id,
            },
            config={"configurable": {"moldy_run_id": str(run.id)}},
        )
        assert isinstance(result, ToolMessage) and result.status == "error"
        return result

    if approved and status is None:
        with pytest.raises(ToolRecoveryBlocked) as blocked:
            await dispatch()
        code = run_error_code(blocked.value, "unexpected")
        assert code == "recovery_effect_unconfirmed"
        event = run_terminal_event(
            str(run.conversation_id), str(run.id), "failed", PendingInterrupts(), error_code=code
        ).model_dump()
        assert event["code"] == code
        assert event["message"] == "Confirm whether the previous action took effect."
    else:
        result = await dispatch()
        assert (MAY_HAVE_RUN in result.content) == (approved and status == 503)
    assert (
        await dispatch()
    ).content == "이번 호출에 쓸 수 있는 승인이 없습니다. 다시 요청해 주세요."
    assert received == ([1] if approved else [])
    grant = (
        await db.scalars(select(ApprovalGrant).execution_options(populate_existing=True))
    ).one()
    receipt = await db.get(ConversationRunToolReceipt, (run.id, call.call_id))
    if not approved:
        assert grant.status == "rejected" and grant.consumed_at is None
        assert receipt is None
        return
    assert grant.status == "consumed" and grant.consumed_run_id == run.id
    assert receipt and receipt.approval_grant_id == grant.id
    assert (
        receipt.resource_key == descriptor.resource_key and receipt.effect_kind == "external_write"
    )
    assert (receipt.status, receipt.outcome) == (
        ("started", "unknown") if status is None else ("completed", "tool_error")
    )
    if protocol == "mcp":
        audit = (await db.scalars(select(AuditEvent).filter_by(action=decisions.ACTION))).one()
        assert audit.outcome == "failure" and audit.run_id == str(run.id)
        assert (audit.event_metadata or {}).get("may_have_run", False) is (status != 404)
