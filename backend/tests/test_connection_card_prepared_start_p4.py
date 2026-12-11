"""Tool connection card, step 1-5, a start that fails in the chat worker's executor.

The chat routes resolve the run's tools when they accept the turn; the worker resolves
them again when it starts. A required per-user tool whose binding is missing by then
fails the start. The run must keep what the card needs:

* ``error_code`` is the resolver's own code (``credential_binding_required``), not the
  generic ``runtime_error``;
* ``metadata_json["connection"]`` holds the requirement list (internal values);
* the turn's input stays ``claimed``, so the failed turn can still be retried.

Both executor routes are driven through ``start_conversation_run``:

* the prepared lease (``prepared_run_lease_enabled``): the lease's own resolution raises,
  ``start_owned_run`` wraps it in ``PreparedStartError``;
* the legacy route (lease off): the executor raises the resolver's error while it
  prepares the graph, before any output.

Tool resolution is real (planner, credential resolver, ``build_tools_config``); only the
LLM keys, the lease model / MCP discovery and, on the legacy route, the executor stream
are stubbed.
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.langgraph_agent_stream_runner import execute_agent_stream_langgraph
from app.config import settings
from app.conversation_gate.policy import GatePolicy
from app.credentials import connection_requirements as requirements
from app.exceptions import AppError
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.tool import AgentToolLink, Tool
from app.services import conversation_stream_service as stream_service
from app.services.ag_ui_retry import load_retry_start
from tests.authz import prepared_entry_testkit as ekit
from tests.conftest import TestSession

PAYLOAD = {"messages": [{"role": "user", "content": "look it up"}]}


@pytest.fixture(autouse=True)
def _card_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)


async def _harness(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> ekit.Harness:
    return await ekit.setup(db, tmp_path, monkeypatch, [AIMessage("never")], with_child=False)


async def _unbound_required_tool(harness: ekit.Harness) -> Tool:
    """Link a required per-user tool the caller never connected (after the entry
    resolved its config: the binding is missing by the time the worker starts)."""
    context = harness.seeded.graph.context
    async with TestSession() as db:
        tool = Tool(
            user_id=context.user_id,
            org_id=context.org_id,
            tenant_id=context.tenant_id,
            definition_key="http_request",
            name="private_search",
            parameters={},
            credential_mode="per_user",
            credential_definition_key="http_bearer",
        )
        db.add(tool)
        await db.flush()
        agent_id = harness.seeded.graph.agent_id
        db.add(AgentToolLink(agent_id=agent_id, tool_id=tool.id, required=True))
        await db.commit()
        return tool


async def _claimed_input(harness: ekit.Harness) -> uuid.UUID:
    """The turn's input, claimed by the run (as the AG-UI start leaves it)."""
    seeded = harness.seeded
    async with TestSession() as db:
        queued = ConversationRunInput(
            conversation_id=seeded.request.conversation_id,
            agent_id=seeded.graph.agent_id,
            user_id=seeded.graph.context.user_id,
            run_id=seeded.run_id,
            client_request_id="turn-1",
            status="claimed",
            source="chat",
            position=1,
            input_payload=PAYLOAD,
        )
        db.add(queued)
        await db.commit()
        return queued.id


async def _input_status(input_id: uuid.UUID) -> str:
    async with TestSession() as db:
        queued = await db.get(ConversationRunInput, input_id)
    assert queued is not None
    return queued.status


async def _retry_allowed(harness: ekit.Harness, input_id: uuid.UUID) -> bool:
    """The real retry eligibility check of the failed turn."""
    seeded = harness.seeded
    async with TestSession() as db:
        conversation = await db.get_one(Conversation, seeded.request.conversation_id)
        try:
            await load_retry_start(
                db,
                context=seeded.graph.context,
                conversation=conversation,
                input_id=input_id,
                public_run_id="retry",
            )
        except AppError:
            return False
    return True


def _assert_connection_kept(row: ConversationRun, tool: Tool, harness: ekit.Harness) -> None:
    stored = (row.metadata_json or {}).get(requirements.CONNECTION_KEY)
    assert isinstance(stored, list)
    assert requirements.resources_of(stored) == {("tool", str(tool.id))}
    [item] = stored
    assert (item["reason"], item["required"], item["connect"]["kind"]) == (
        "missing",
        True,
        "binding",
    )
    # Internal values: the subject stays for the snapshot's own visibility judgement.
    assert item["subject_user_id"] == str(harness.seeded.graph.context.user_id)


async def test_a_prepared_start_without_a_required_binding_keeps_the_card(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = await _harness(db, tmp_path, monkeypatch)
    cfg = await ekit.entry_cfg(harness)
    tool = await _unbound_required_tool(harness)
    input_id = await _claimed_input(harness)
    assert settings.prepared_run_lease_enabled is True

    row = await ekit.run_through_worker(
        harness, harness.seeded.run_id, cfg, PAYLOAD, execute_agent_stream_langgraph
    )

    # The lease resolved again (under the run lock) and refused before materializing.
    assert [locked for _, locked in harness.resolutions] == [True]
    assert harness.leases == []
    assert (row.status, row.error_code) == ("failed", "credential_binding_required")
    _assert_connection_kept(row, tool, harness)
    assert await _input_status(input_id) == "claimed"
    assert await _retry_allowed(harness, input_id)


async def test_a_legacy_start_failing_in_graph_preparation_keeps_the_card(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = await _harness(db, tmp_path, monkeypatch)
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    cfg = await ekit.entry_cfg(harness)
    tool = await _unbound_required_tool(harness)
    input_id = await _claimed_input(harness)
    seeded = harness.seeded
    streamed: list[Any] = []

    async def executor(cfg: Any, payload: Any, **_kwargs: Any) -> AsyncGenerator[str, None]:
        # Graph preparation resolves the run's tools again (real resolver) and fails
        # before the first chunk.
        async with TestSession() as session:
            await stream_service.resolve_agent_context(
                session, seeded.request.conversation_id, seeded.user, context=seeded.graph.context
            )
        streamed.append(payload)
        yield ""

    row = await ekit.run_through_worker(harness, seeded.run_id, cfg, PAYLOAD, executor)

    assert streamed == []
    assert harness.leases == []
    assert (row.status, row.error_code) == ("failed", "credential_binding_required")
    _assert_connection_kept(row, tool, harness)
    assert await _input_status(input_id) == "claimed"
    assert await _retry_allowed(harness, input_id)


async def test_a_protected_legacy_start_keeps_the_plain_failure_and_no_card(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: in a protected conversation (the gate projects output) the same failure
    keeps the body-free code and stores no requirement."""
    harness = await _harness(db, tmp_path, monkeypatch)
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    seeded = harness.seeded
    cfg = await ekit.entry_cfg(harness)
    # The run was admitted by the conversation gate; the worker pins that admission.
    policy = GatePolicy(cfg.org_context.tenant_id, "enforce")
    cfg = dataclasses.replace(cfg, conversation_gate=policy)
    async with TestSession() as session:
        run = await session.get_one(ConversationRun, seeded.run_id)
        run.metadata_json = {
            **(run.metadata_json or {}),
            ADMISSION_METADATA_KEY: policy.to_snapshot(),
        }
        await session.commit()
    await _unbound_required_tool(harness)
    attached: list[AppError] = []

    async def executor(cfg: Any, payload: Any, **_kwargs: Any) -> AsyncGenerator[str, None]:
        try:
            async with TestSession() as session:
                await stream_service.resolve_agent_context(
                    session,
                    seeded.request.conversation_id,
                    seeded.user,
                    context=seeded.graph.context,
                )
        except AppError as exc:
            attached.append(exc)
            raise
        yield ""

    row = await ekit.run_through_worker(harness, seeded.run_id, cfg, PAYLOAD, executor)

    # The resolver did attach what to connect; the protected run does not keep it.
    [error] = attached
    assert requirements.requirements_of(error)
    assert (row.status, row.error_code) == ("failed", "runtime_error")
    assert requirements.CONNECTION_KEY not in (row.metadata_json or {})


async def test_a_legacy_start_failing_for_another_reason_keeps_no_card(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: an ordinary preparation failure stays ``runtime_error`` with nothing kept."""
    harness = await _harness(db, tmp_path, monkeypatch)
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    cfg = await ekit.entry_cfg(harness)

    async def executor(cfg: Any, payload: Any, **_kwargs: Any) -> AsyncGenerator[str, None]:
        raise AppError("graph_unavailable", "graph could not be built", 500)
        yield ""

    row = await ekit.run_through_worker(harness, harness.seeded.run_id, cfg, PAYLOAD, executor)

    assert (row.status, row.error_code) == ("failed", "runtime_error")
    assert requirements.CONNECTION_KEY not in (row.metadata_json or {})


async def test_a_prepared_start_with_the_card_off_keeps_no_requirements(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: without the card flag the resolver attaches nothing, so nothing is kept
    (the code still comes from the prepared start's cause, as before)."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    harness = await _harness(db, tmp_path, monkeypatch)
    cfg = await ekit.entry_cfg(harness)
    await _unbound_required_tool(harness)

    row = await ekit.run_through_worker(
        harness, harness.seeded.run_id, cfg, PAYLOAD, execute_agent_stream_langgraph
    )

    assert (row.status, row.error_code) == ("failed", "credential_binding_required")
    assert requirements.CONNECTION_KEY not in (row.metadata_json or {})
