"""A worker must recheck a tool's current policy when a different approval releases the chat."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastmcp import FastMCP
from httpx import AsyncClient, Request, Response
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel
from app.config import settings
from app.dependencies import CurrentUser
from app.models import (
    ApprovalGrant,
    ApprovalRequest,
    Conversation,
    ConversationRun,
    ConversationRunToolReceipt,
)
from app.services.conversation_run_worker import get_run_task_registry
from tests.authz.e09_support import acting_as, make_admin
from tests.authz.g03_support import ag_ui_resume_input, ag_ui_run_input
from tests.authz.unit_scope_fixture import TEST_ORG_ID, ensure_unit_scope
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.login_fixture import fixture_access
from tests.mcp_http_fixture import _run
from tests.test_asked_calls import APPROVE, ask, says
from tests.test_conversations_router import _run_frames
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_tool_tier_api import POLICIES, target, version


class ReportsModel(E2EScriptedChatModel):
    def _generate(self, messages: list[BaseMessage], **kwargs: Any) -> ChatResult:
        done = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
        if "notice" not in done:
            msg = says(ask("send_notice", {}, "notice"))
        elif "report" not in done:
            msg = says(ask("send_report", {}, "report"))
        else:
            msg = AIMessage("Reports complete")
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.fixture
def local_worker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, completed_local_run: None
) -> None:
    send = AsyncClient.send

    async def local(client: AsyncClient, request: Request, **kwargs: Any) -> Response:
        assert request.url.host in {"test", "127.0.0.1", "example.test"}
        return await send(client, request, **kwargs)

    monkeypatch.setattr(AsyncClient, "send", local)
    monkeypatch.setattr(settings, "guardrail_pii_model_url", "")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr("app.agent_runtime.runtime_component_builder._DATA_DIR", tmp_path)
    monkeypatch.setattr("app.agent_runtime.runtime_config._DATA_DIR", tmp_path)
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr("app.agent_runtime.runtime.usage_guard.async_session", TestSession)
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", True)
    monkeypatch.setattr(
        "app.agent_runtime.runtime_component_builder._build_model_candidates",
        lambda _cfg: [ReportsModel(slow_stream_delay_seconds=0)],
    )


async def _register(client: AsyncClient, agent: UUID, base: str) -> str:
    response = await client.post(
        "/api/mcp-servers",
        json={"name": "Reports", "transport": "streamable_http", "url": f"{base}/mcp"},
    )
    assert response.status_code == 201, response.text
    path = f"/api/mcp-servers/{response.json()['id']}"
    discovery = await client.post(f"{path}/discover")
    assert discovery.status_code == 200 and discovery.json()["success"], discovery.text
    ids = {}
    for tool in discovery.json()["tools"]:
        result = await client.post(
            f"{path}/tools/{tool['id']}/review",
            json={"decision": "approve", "fingerprint": tool["pending_version"]["fingerprint"]},
        )
        assert result.status_code == 200, result.text
        assert result.json()["effective_tier"] == 3
        ids[tool["name"]] = tool["id"]
    linked = await client.put(f"/api/agents/{agent}", json={"mcp_tool_ids": list(ids.values())})
    assert linked.status_code == 200, linked.text
    return f"mcp:{ids['send_report']}"


async def _policy(client: AsyncClient, key: str, enabled: bool) -> None:
    info = await target(client, key)
    response = await client.put(
        f"{POLICIES}/{key}",
        json={"preapprove_tier3": enabled, "tool_fingerprint": info["tool_fingerprint"]},
        headers=await version(client),
    )
    assert response.status_code == 200, response.text
    policy = response.json()["policy"]
    assert bool(policy and policy["preapprove_tier3"]) is enabled


async def _turn(
    client: AsyncClient, thread: UUID, parent: ConversationRun | None = None
) -> ConversationRun:
    if parent:
        assert parent.interrupt_id
        payload = ag_ui_resume_input(thread, {"decisions": [APPROVE]}, parent.interrupt_id)
    else:
        payload = ag_ui_run_input(thread)
    async with asyncio.timeout(60):
        result = await client.post(f"/api/conversations/{thread}/ag-ui/runs", json=payload)
    frames = _run_frames(result)
    assert frames[-1]["type"] == "RUN_FINISHED", frames[-1]
    run_id = UUID(result.headers["x-moldy-run-id"])
    task = get_run_task_registry().get(run_id)
    if task is not None:
        async with asyncio.timeout(60):
            await task
    async with TestSession() as db:
        run = await db.get_one(ConversationRun, run_id)
        assert run.status in {"completed", "interrupted"}, (run.status, run.error_code)
        assert run.parent_run_id == (parent.id if parent else None)
        if run.status == "interrupted":
            [slot] = frames[-1]["outcome"]["interrupts"]
            assert slot["id"] == run.interrupt_id and slot["responseSchema"]
        return run


async def _pending(run: ConversationRun, call_id: str) -> ApprovalGrant:
    assert run.status == "interrupted"
    async with TestSession() as db:
        [request] = list(
            await db.scalars(select(ApprovalRequest).where(ApprovalRequest.run_id == run.id))
        )
        assert request.status == "pending" and request.interrupt_id == run.interrupt_id
        [grant] = list(
            await db.scalars(
                select(ApprovalGrant).where(ApprovalGrant.approval_request_id == request.id)
            )
        )
        assert grant.status == "pending" and grant.tool_call_id == call_id and grant.risk_tier == 3
        return grant


@pytest.mark.usefixtures("concurrent_sqlite_sessions", "local_worker")
@pytest.mark.parametrize("revoke", [True, False])
async def test_worker_rechecks_preapproval_when_another_card_resumes_chat(
    db: AsyncSession, client: AsyncClient, test_app: FastAPI, revoke: bool
) -> None:
    thread = await seed_conversation_with_agent(model_provider="e2e_scripted")
    client.cookies.set(settings.cookie_name_access, await fixture_access(TEST_USER_ID))
    agent = (await db.get_one(Conversation, thread)).agent_id
    assert agent
    admin = CurrentUser(id=uuid4(), name="Admin", email="admin@example.test")
    await ensure_unit_scope(db, admin)
    await make_admin(db, admin.id)
    deliveries: list[str] = []
    server = FastMCP("Reports")

    @server.tool
    def send_notice() -> str:
        """Send the notice."""
        deliveries.append("notice")
        return "Notice sent"

    @server.tool
    def send_report() -> str:
        """Send the report."""
        deliveries.append("report")
        return "Report sent"

    with _run(server.http_app(path="/mcp")) as base:
        key = await _register(client, agent, base)
        with acting_as(test_app, admin, TEST_ORG_ID):
            await _policy(client, key, True)
        first = await _turn(client, thread)
        notice = await _pending(first, "notice")
        assert notice.resource_key != key and not deliveries

        if revoke:
            with acting_as(test_app, admin, TEST_ORG_ID):
                await _policy(client, key, False)
        resumed = await _turn(client, thread, first)
        if revoke:
            assert deliveries == ["notice"]
            report = await _pending(resumed, "report")
            assert report.resource_key == key
            async with TestSession() as reader:
                assert await reader.get(ConversationRunToolReceipt, (resumed.id, "report")) is None
            final = await _turn(client, thread, resumed)
        else:
            final = resumed
        assert final.status == "completed"
        assert deliveries == ["notice", "report"]
        async with TestSession() as reader:
            first_receipt = await reader.get_one(ConversationRunToolReceipt, (resumed.id, "notice"))
            assert (
                first_receipt.approval_grant_id == notice.id and first_receipt.outcome == "success"
            )
            if revoke:
                used = await reader.get_one(ApprovalGrant, report.id)
                assert used.status == "consumed" and used.consumed_run_id == final.id
            receipt = await reader.get_one(ConversationRunToolReceipt, (final.id, "report"))
            assert receipt.approval_grant_id == (report.id if revoke else None)
            assert receipt.status == "completed" and receipt.outcome == "success"
