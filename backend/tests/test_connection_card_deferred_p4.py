"""Tool connection card, step 1-5 (acceptance 1-A23), deferred AG-UI delivery.

A confirmed approval is accepted as a sealed delivery and started later by
``dispatch_ag_ui_run_here`` (``_start_delivery`` -> ``_prepare``). When its tool resolution
hits provider trouble on a required OAuth MCP server (token refresh answered 503,
``CREDENTIAL_TEMPORARILY_UNAVAILABLE``):

* the dispatch does not raise; the run ends failed with that code and keeps what to
  connect for the card, so the recovery sweep (``recover_ag_ui_deliveries``) neither calls
  the provider again nor launches anything;
* in a protected conversation (the run carries a conversation gate admission) the run
  fails under the delivery's own code ``ag_ui_delivery_unavailable`` and stores nothing.

Acceptance, delivery, tool resolution (planner, credential resolver, MCP token refresh,
``build_tools_config``) and the failure bookkeeping are real; only the LLM key lookup, the
model stream and the OAuth provider's token endpoint are stubbed.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import pytest
from ag_ui.core import RunAgentInput
from starlette.requests import Request

from app.agent_runtime import checkpointer, langgraph_agent_stream_runner
from app.approvals import service as approvals
from app.config import settings
from app.conversation_gate.policy import current_web_ingress_policy
from app.credentials import connection_requirements as requirements
from app.credentials import tenant_encryption
from app.credentials.registry import registry
from app.exceptions import AppError
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.organization import Tenant
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY
from app.services import ag_ui_deferred_delivery as delivery
from app.services import (
    conversation_run_queue_worker,
    conversation_run_worker,
    conversation_stream_service,
)
from app.services.ag_ui_submission import submit_ag_ui_run
from app.services.conversation_run_task_registry import RunTaskRegistry
from tests.conftest import TestSession, override_get_current_user
from tests.test_ag_ui_pending_checkpoint import PausedChat, ask
from tests.test_ag_ui_pending_checkpoint import chat as chat

PAYLOAD = {
    "action_requests": [{"name": "review_note", "args": {"body": "Fixture note"}}],
    "review_configs": [{"action_name": "review_note", "allowed_decisions": ["approve"]}],
}
ANSWER = {"decisions": [{"type": "approve"}]}
TOKEN_URL = "https://issuer.example/token"
TRANSIENT = "CREDENTIAL_TEMPORARILY_UNAVAILABLE"


@pytest.fixture(autouse=True)
def _card_on(chat: PausedChat, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    for module in (
        conversation_run_queue_worker,
        conversation_run_worker,
        conversation_stream_service,
    ):
        monkeypatch.setattr(module, "async_session", TestSession)
    monkeypatch.setattr(checkpointer, "_checkpointer", chat.saver)

    async def llm_key(*_a: object, **_k: object) -> str:
        return "sk-fixture"

    monkeypatch.setattr(conversation_stream_service, "resolve_llm_api_key_for_agent", llm_key)


def _provider_down(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The OAuth provider's token endpoint answers 503 (provider trouble); returns the
    refresh tokens it was called with."""
    calls: list[str] = []

    async def refresh(credentials: dict[str, Any]) -> dict[str, Any]:
        calls.append(str(credentials.get("refresh_token")))
        request = httpx.Request("POST", TOKEN_URL)
        raise httpx.HTTPStatusError(
            "503 from provider", request=request, response=httpx.Response(503, request=request)
        )

    monkeypatch.setattr(registry.require("mcp_oauth2"), "pre_authentication", refresh)
    return calls


async def _required_oauth_mcp(chat: PausedChat) -> McpServer:
    """A required per-user OAuth MCP server of the caller's own, bound to the caller's
    connection whose access token has expired (the run must refresh it)."""
    db, context = chat.db, chat.context
    agent = await db.get_one(Agent, chat.run.agent_id)
    server = McpServer(
        user_id=context.user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        name="calendar",
        transport="streamable_http",
        url="https://mcp.example.test",
        credential_mode="per_user",
        credential_definition_key="mcp_oauth2",
    )
    db.add(server)
    await db.flush()
    mcp_tool = McpTool(server_id=server.id, name="calendar-tool", input_schema={})
    db.add(mcp_tool)
    credential = Credential(
        user_id=context.user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        scope="personal",
        definition_key="mcp_oauth2",
        name="Calendar",
        data_encrypted="x",
        key_id="k1",
    )
    db.add(credential)
    await db.flush()
    await tenant_encryption.seal(
        credential,
        {
            "access_token": "old",
            "refresh_token": "refresh-1",
            "expires_at": time.time() - 100,
            "access_token_url": TOKEN_URL,
            "client_id": "cid",
            "authentication": "none",
        },
        db=db,
    )
    db.add(
        ResourceCredentialBinding(
            org_id=context.org_id,
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            resource_type="mcp_server",
            resource_id=server.id,
            credential_id=credential.id,
        )
    )
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp_tool.id, required=True))
    await db.commit()
    return server


async def _accepted_resume(chat: PausedChat, monkeypatch: pytest.MonkeyPatch) -> UUID:
    """The first run paused on an approval (it left nothing out); the confirmed approval is
    accepted as a sealed delivery whose launch is lost. Returns the resume run id."""
    graph = chat.graph(review=ask(PAYLOAD))
    paused = await graph.ainvoke({"answers": []}, chat.config())
    (slot,) = paused["__interrupt__"]
    chat.run.metadata_json = {**(chat.run.metadata_json or {}), requirements.SKIPPED_KEY: []}
    await chat.set_reported_interrupt(slot.id)
    await approvals.record_pending(
        chat.db,
        chat.run,
        [approvals.PendingInterrupt(slot.id, PAYLOAD)],
        origin=approvals.RunOrigin(),
    )
    await chat.db.commit()
    command = RunAgentInput.model_validate(
        {
            "threadId": str(chat.conversation.id),
            "runId": "deferred-connection-card",
            "protocolVersion": "1.0",
            "messages": [],
            "resume": [{"interruptId": slot.id, "status": "resolved", "payload": ANSWER}],
        }
    )
    with monkeypatch.context() as accepting:
        accepting.setattr(
            "app.services.ag_ui_submission.runs_on_worker", AsyncMock(return_value=False)
        )
        lost_launch = AsyncMock()
        accepting.setattr(delivery, "dispatch_ag_ui_run", lost_launch)
        accepted = await submit_ag_ui_run(
            chat.db,
            request=Request({"type": "http", "headers": []}),
            context=chat.context,
            user=await override_get_current_user(),
            conversation=chat.conversation,
            run_input=command,
        )
    assert accepted.run_id is not None
    lost_launch.assert_awaited_once_with(accepted.run_id)
    run = await chat.db.get_one(ConversationRun, accepted.run_id)
    assert (run.source, run.status, run.parent_run_id) == ("resume", "queued", chat.run.id)
    await chat.db.commit()
    return accepted.run_id


async def _protect(chat: PausedChat, run_id: UUID) -> None:
    """The resume run was admitted by the conversation gate (a protected conversation)."""
    run = await chat.db.get_one(ConversationRun, run_id)
    tenant = await chat.db.get_one(Tenant, chat.context.tenant_id)
    tenant.settings = {
        key: value
        for key, value in (tenant.settings or {}).items()
        if key not in {SETTINGS_KEY, WEB_PUBLISHED_KEY}
    }
    await chat.db.flush()
    policy = await current_web_ingress_policy(chat.db, chat.context.tenant_id)
    assert policy.mode == "enforce" and policy.surface == "web_chat"
    run.metadata_json = {**(run.metadata_json or {}), ADMISSION_METADATA_KEY: policy.to_snapshot()}
    await chat.db.commit()


def _streams(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """The model stream: records each start (none is expected) and answers."""
    seen: list[object] = []

    async def stream(cfg: object, **_kwargs: Any) -> AsyncIterator[str]:
        seen.append(cfg)
        yield 'event: message_end\ndata: {"content":"Approved","usage":{}}\n\n'

    monkeypatch.setattr(langgraph_agent_stream_runner, "_run_langgraph_agent_stream", stream)
    return seen


def _resolution_errors(monkeypatch: pytest.MonkeyPatch) -> list[BaseException]:
    """Pass-through spy on the delivery's real tool resolution, keeping what it raised."""
    raised: list[BaseException] = []
    real = conversation_run_queue_worker.resolve_agent_context

    async def spy(*args: Any, **kwargs: Any) -> Any:
        try:
            return await real(*args, **kwargs)
        except BaseException as error:
            raised.append(error)
            raise

    monkeypatch.setattr(conversation_run_queue_worker, "resolve_agent_context", spy)
    return raised


async def _deliver(run_id: UUID) -> tuple[ConversationRun | None, bool]:
    """Start the accepted delivery here; ``(returned run, whether a task was launched)``."""
    registry_ = RunTaskRegistry(worker_instance_id="deferred-connection-card")
    try:
        returned = await delivery.dispatch_ag_ui_run_here(run_id, registry=registry_)
        task = registry_.get(run_id)
        if task is not None:
            await asyncio.wait_for(task, timeout=15)
    finally:
        await registry_.shutdown()
    return returned, task is not None


async def _sweep() -> tuple[int, bool]:
    """The recovery sweep; ``(runs it launched, whether it registered any task)``."""
    registry_ = RunTaskRegistry(worker_instance_id="deferred-connection-card-sweep")
    try:
        launched = await delivery.recover_ag_ui_deliveries(registry=registry_)
        tasks = bool(registry_.active_run_ids())
    finally:
        await registry_.shutdown()
    return launched, tasks


async def _stored(run_id: UUID) -> ConversationRun:
    async with TestSession() as fresh:
        run = await fresh.get(ConversationRun, run_id)
    assert run is not None
    return run


async def test_provider_trouble_on_a_required_oauth_mcp_fails_the_delivery_once(
    chat: PausedChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = await _required_oauth_mcp(chat)
    run_id = await _accepted_resume(chat, monkeypatch)
    calls = _provider_down(monkeypatch)
    seen = _streams(monkeypatch)
    raised = _resolution_errors(monkeypatch)

    returned, launched = await _deliver(run_id)

    assert [getattr(error, "code", None) for error in raised] == [TRANSIENT]
    assert calls == ["refresh-1"]
    assert seen == [] and not launched
    assert returned is not None and returned.status == "failed"
    run = await _stored(run_id)
    assert (run.status, run.is_active, run.error_code) == ("failed", False, TRANSIENT)
    stored = (run.metadata_json or {}).get(requirements.CONNECTION_KEY) or []
    assert requirements.resources_of(stored) == {("mcp_server", str(server.id))}
    assert [req["reason"] for req in stored] == ["transient"]

    launched_count, tasks = await _sweep()
    assert (launched_count, tasks) == (0, False)
    assert calls == ["refresh-1"]
    assert len(raised) == 1 and seen == []
    again = await _stored(run_id)
    assert (again.status, again.error_code) == ("failed", TRANSIENT)


@pytest.mark.usefixtures("automatic_web_protection")
async def test_a_protected_delivery_keeps_its_own_code_and_stores_no_connection(
    chat: PausedChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _required_oauth_mcp(chat)
    await _protect(chat, chat.run.id)
    run_id = await _accepted_resume(chat, monkeypatch)
    calls = _provider_down(monkeypatch)
    seen = _streams(monkeypatch)
    raised = _resolution_errors(monkeypatch)

    returned, launched = await _deliver(run_id)

    assert [getattr(error, "code", None) for error in raised] == [TRANSIENT]
    assert calls == ["refresh-1"]
    assert seen == [] and not launched
    assert returned is not None and returned.status == "failed"
    run = await _stored(run_id)
    assert (run.status, run.is_active) == ("failed", False)
    assert ADMISSION_METADATA_KEY in (run.metadata_json or {})
    assert run.error_code == "ag_ui_delivery_unavailable"
    assert requirements.CONNECTION_KEY not in (run.metadata_json or {})

    assert await _sweep() == (0, False)
    assert calls == ["refresh-1"]


async def test_a_bare_temporary_failure_also_ends_the_delivery_instead_of_retrying(
    chat: PausedChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 503 ends the run even when nothing to connect came with it (plan 1-5: the new
    503 is not raised again), so the sweep does not call the provider every round."""
    run_id = await _accepted_resume(chat, monkeypatch)
    seen = _streams(monkeypatch)
    attempts: list[int] = []

    async def refuse(*_a: Any, **_k: Any) -> Any:
        attempts.append(1)
        raise AppError(TRANSIENT, "잠시 연결할 수 없어요.", 503)

    monkeypatch.setattr(conversation_run_queue_worker, "resolve_agent_context", refuse)

    returned, launched = await _deliver(run_id)

    assert attempts == [1] and seen == [] and not launched
    assert returned is not None and returned.status == "failed"
    run = await _stored(run_id)
    assert (run.status, run.error_code) == ("failed", TRANSIENT)
    assert requirements.CONNECTION_KEY not in (run.metadata_json or {})
    assert await _sweep() == (0, False)
    assert attempts == [1]
