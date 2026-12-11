"""Tool connection card, step 1-1, resume scope on the deferred AG-UI delivery.

A confirmed approval is accepted as a sealed delivery and started later by
``dispatch_ag_ui_run_here`` (``_start_delivery`` -> ``_prepare``). The resume continues
calls planned with its first run's tools:

* an optional tool the first run already started without, still unconnected, stays out:
  the resume starts without it;
* an optional tool the first run had, now unconnected, fails the resume with
  ``credential_binding_required`` as before instead of silently disappearing.

Acceptance, delivery, tool resolution (planner, credential resolver, ``build_tools_config``)
and the resume scope are real; only the LLM key lookup and the model stream are stubbed.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from ag_ui.core import RunAgentInput
from langgraph.types import Command
from starlette.requests import Request

from app.agent_runtime import checkpointer, langgraph_agent_stream_runner
from app.agent_runtime.runtime_config import AgentConfig
from app.approvals import service as approvals
from app.authz.org_context import OrgContext
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.tool import AgentToolLink, Tool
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


def _ids(configs: list[dict[str, Any]]) -> set[str]:
    return {str(config.get("tool_id")) for config in configs}


async def _tools(chat: PausedChat) -> tuple[Tool, Tool]:
    """A required tool that needs no connection (every run keeps it) and an optional
    per-user tool the caller never connected, both the caller's own."""
    db, context = chat.db, chat.context
    agent = await db.get_one(Agent, chat.run.agent_id)

    def tool(name: str) -> Tool:
        return Tool(
            user_id=context.user_id,
            org_id=context.org_id,
            tenant_id=context.tenant_id,
            definition_key="http_request",
            name=name,
            parameters={},
        )

    kept, optional = tool("kept_lookup"), tool("optional_search")
    optional.credential_mode, optional.credential_definition_key = "per_user", "http_bearer"
    db.add_all((kept, optional))
    await db.flush()
    db.add(AgentToolLink(agent_id=agent.id, tool_id=kept.id, required=True))
    db.add(AgentToolLink(agent_id=agent.id, tool_id=optional.id))
    await db.commit()
    return kept, optional


async def _first_run_left_out(
    chat: PausedChat, user: CurrentUser, context: OrgContext
) -> list[dict[str, Any]]:
    """What a first start of this conversation leaves out (real resolution, no scope)."""
    cfg = await conversation_stream_service.resolve_agent_context(
        chat.db, chat.conversation.id, user, context=context
    )
    return list(cfg.connection_skipped)


async def _accepted_resume(
    chat: PausedChat, monkeypatch: pytest.MonkeyPatch, left_out: list[dict[str, Any]]
) -> UUID:
    """The first run paused on an approval and kept ``left_out``; the confirmed approval is
    accepted as a sealed delivery whose launch is lost. Returns the resume run id."""
    graph = chat.graph(review=ask(PAYLOAD))
    paused = await graph.ainvoke({"answers": []}, chat.config())
    (slot,) = paused["__interrupt__"]
    chat.run.metadata_json = {**(chat.run.metadata_json or {}), requirements.SKIPPED_KEY: left_out}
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
            "runId": "deferred-connection-resume",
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


def _streams(monkeypatch: pytest.MonkeyPatch) -> list[AgentConfig]:
    """The model stream: records the config it runs with and answers."""
    seen: list[AgentConfig] = []

    async def stream(
        cfg: AgentConfig, *, stream_input: Command, moldy_source: str, **_kwargs: Any
    ) -> AsyncIterator[str]:
        assert moldy_source == "resume" and isinstance(stream_input, Command)
        seen.append(cfg)
        yield 'event: message_end\ndata: {"content":"Approved","usage":{}}\n\n'

    monkeypatch.setattr(langgraph_agent_stream_runner, "_run_langgraph_agent_stream", stream)
    return seen


def _resolution_errors(monkeypatch: pytest.MonkeyPatch) -> list[BaseException]:
    """Pass-through spy on the delivery's real tool resolution, keeping what it raised:
    the delivery turns a start-stage refusal into its own failure code."""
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
    registry = RunTaskRegistry(worker_instance_id="deferred-connection-resume")
    try:
        returned = await delivery.dispatch_ag_ui_run_here(run_id, registry=registry)
        task = registry.get(run_id)
        if task is not None:
            await asyncio.wait_for(task, timeout=15)
    finally:
        await registry.shutdown()
    return returned, task is not None


async def _stored(run_id: UUID) -> ConversationRun:
    async with TestSession() as fresh:
        run = await fresh.get(ConversationRun, run_id)
    assert run is not None
    return run


async def test_a_deferred_resume_stays_without_what_its_first_run_left_out(
    chat: PausedChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept, optional = await _tools(chat)
    owner = await override_get_current_user()
    left_out = await _first_run_left_out(chat, owner, chat.context)
    assert requirements.resources_of(left_out) == {("tool", str(optional.id))}
    run_id = await _accepted_resume(chat, monkeypatch, left_out)
    seen = _streams(monkeypatch)
    raised = _resolution_errors(monkeypatch)

    returned, launched = await _deliver(run_id)

    assert raised == []
    assert returned is not None and launched
    [cfg] = seen
    assert _ids(cfg.tools_config) == {str(kept.id)}
    run = await _stored(run_id)
    assert (run.status, run.error_code) == ("completed", None)
    assert requirements.resources_of((run.metadata_json or {}).get(requirements.SKIPPED_KEY)) == {
        ("tool", str(optional.id))
    }


async def test_a_deferred_resume_fails_when_a_tool_its_first_run_had_lost_its_connection(
    chat: PausedChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    _kept, optional = await _tools(chat)
    # The first run had every tool: it left nothing out.
    run_id = await _accepted_resume(chat, monkeypatch, [])
    seen = _streams(monkeypatch)
    raised = _resolution_errors(monkeypatch)

    returned, launched = await _deliver(run_id)

    assert [getattr(error, "code", None) for error in raised] == ["credential_binding_required"]
    assert seen == [] and not launched
    assert returned is not None and returned.status == "failed"
    run = await _stored(run_id)
    assert (run.status, run.is_active) == ("failed", False)
    # The delivery keeps the connection code and what to connect for the card (1-5).
    assert run.error_code == "credential_binding_required"
    stored = (run.metadata_json or {}).get(requirements.CONNECTION_KEY)
    assert requirements.resources_of(stored) == {("tool", str(optional.id))}
