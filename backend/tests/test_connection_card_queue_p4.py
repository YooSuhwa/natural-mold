"""Tool connection card, step 1-5 on the queue launch: a queued chat turn whose required
tool has no connection keeps what to connect.

A normal queued chat input (not a resume) is claimed by the API and launched by the run
worker. Its agent has a required per-user tool the caller never connected, so resolving
the run fails with ``credential_binding_required``. With the card flag on, the run fails
with that code (not ``queue_rehydrate_failed``), keeps the requirement in
``run.metadata_json["connection"]``, and the conversation snapshot shows it as a card.
With the flag off, or in a protected conversation (gate admission pinned on the run),
the run shows the plain failure and keeps nothing.

Tool resolution, the credential resolver, ``connection_error``, ``store_connection`` and
the snapshot loader are real; only the LLM key lookup, the executor stream and the
checkpointer (empty, in memory) are stubbed.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Iterator
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate.policy import GatePolicy
from app.conversation_runs import site
from app.credentials import connection_requirements as requirements
from app.exceptions import AppError
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.jobs import registry
from app.jobs.worker import Worker
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.tool import AgentToolLink, Tool
from app.services import (
    conversation_run_queue_service,
    conversation_run_queue_worker,
    conversation_run_worker,
)
from app.services import conversation_stream_service as stream_service
from app.services.ag_ui_snapshot import load_ag_ui_snapshot
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent

OWNER = unit_context(TEST_USER_ID)


@pytest.fixture(autouse=True)
def executed(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    """Card flag on, runs handed to a job worker, no LLM key lookup; yields the executor
    calls (none expected: the run fails before it starts)."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    monkeypatch.setattr("app.services.conversation_stream_service.async_session", TestSession)
    monkeypatch.setattr("app.services.conversation_run_worker.async_session", TestSession)
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", InMemorySaver)

    async def llm_key(*_a: object, **_k: object) -> str:
        return "sk-fixture"

    monkeypatch.setattr(stream_service, "resolve_llm_api_key_for_agent", llm_key)

    seen: list[Any] = []

    async def executor(cfg: Any, payload: Any, **_: Any) -> AsyncGenerator[str, None]:
        seen.append(cfg)
        if False:
            yield ""

    monkeypatch.setattr(conversation_run_queue_worker, "execute_agent_stream_langgraph", executor)
    monkeypatch.setattr(conversation_run_queue_worker, "execute_agent_stream", executor)

    saved = dict(registry._TYPES)
    site.forget_workers()
    conversation_run_worker.reset_run_task_registry_for_tests(
        conversation_run_worker.RunTaskRegistry(worker_instance_id="this-process")
    )
    yield seen
    site.serve_runs(False)
    registry._TYPES.clear()
    registry._TYPES.update(saved)


async def _required_tool(db: AsyncSession, conversation_id: uuid.UUID) -> Tool:
    """A required per-user tool of the conversation's agent, never connected by the caller."""
    conversation = await db.get_one(Conversation, conversation_id)
    tool = Tool(
        user_id=OWNER.user_id,
        org_id=OWNER.org_id,
        tenant_id=OWNER.tenant_id,
        definition_key="http_request",
        name="crm_lookup",
        parameters={},
        credential_mode="per_user",
        credential_definition_key="http_bearer",
    )
    db.add(tool)
    await db.flush()
    db.add(AgentToolLink(agent_id=conversation.agent_id, tool_id=tool.id, required=True))
    await db.commit()
    return tool


async def _queued_chat(db: AsyncSession, *, protected: bool = False) -> tuple[uuid.UUID, Tool]:
    """A plain queued chat input of a conversation whose agent needs the unconnected tool.
    ``protected``: the input carries a gate admission, so its run pins it on claim."""
    conversation_id = await seed_conversation_with_agent()
    tool = await _required_tool(db, conversation_id)
    queued = await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=OWNER,
        client_request_id=str(uuid.uuid4()),
        source="chat",
        input_payload={"messages": [{"role": "user", "content": "고객 정보 찾아줘"}]},
        attachment_ids=[],
        checkpoint_id=None,
        priority=0,
    )
    if protected:
        policy = GatePolicy(tenant_id=OWNER.tenant_id, mode="enforce", configured_mode="enforce")
        queued.admission_policy_snapshot = policy.to_snapshot()
        queued.admission_policy_version = policy.version
        queued.admission_inspection_status = "complete"
        queued.admission_detector_version = policy.detector_version
    await db.commit()
    return conversation_id, tool


async def _launch_by_worker(conversation_id: uuid.UUID) -> uuid.UUID:
    """The API claims the input and hands its run to the run worker, which launches it."""
    worker = Worker(worker_id="runs-1", concurrency=2, maker=TestSession, types=site.CHAT_JOBS)
    await worker._beat_worker()
    site.forget_workers()
    claimed = await conversation_run_queue_worker.dispatch_next_for_conversation(conversation_id)
    assert claimed is not None and claimed.run_id is not None
    assert await worker.run_once() == 1
    await worker.drain()
    return claimed.run_id


async def _stored(run_id: uuid.UUID) -> tuple[ConversationRun, ConversationRunInput]:
    async with TestSession() as fresh:
        run = await fresh.get(ConversationRun, run_id)
        queued = await fresh.scalar(
            select(ConversationRunInput).where(ConversationRunInput.run_id == run_id)
        )
    assert run is not None and queued is not None
    return run, queued


def _resolution_errors(monkeypatch: pytest.MonkeyPatch) -> list[BaseException]:
    """What the launch's (real) agent resolution raised: proves the plain failures below
    are the missing connection, not some other refusal."""
    real = conversation_run_queue_worker.resolve_agent_context
    raised: list[BaseException] = []

    async def resolve(*args: Any, **kwargs: Any) -> Any:
        try:
            return await real(*args, **kwargs)
        except BaseException as exc:
            raised.append(exc)
            raise

    monkeypatch.setattr(conversation_run_queue_worker, "resolve_agent_context", resolve)
    return raised


async def _snapshot(conversation_id: uuid.UUID) -> Any:
    async with TestSession() as db:
        conversation = await db.get_one(Conversation, conversation_id)
        return await load_ag_ui_snapshot(db, conversation, OWNER)


async def test_a_queued_chat_without_its_required_connection_fails_with_what_to_connect(
    db: AsyncSession, executed: list[Any]
) -> None:
    conversation_id, tool = await _queued_chat(db)

    run_id = await _launch_by_worker(conversation_id)

    assert executed == []
    run, queued = await _stored(run_id)
    assert (run.status, run.error_code) == ("failed", "credential_binding_required")
    assert queued.status == "failed"
    stored = (run.metadata_json or {}).get(requirements.CONNECTION_KEY)
    assert isinstance(stored, list)
    assert requirements.resources_of(stored) == {("tool", str(tool.id))}
    [item] = stored
    # Internal values: whose connection fixes it stays on the run, not in what is shown.
    assert item["subject_user_id"] == str(TEST_USER_ID)
    assert (item["reason"], item["required"], item["fixable_by"]) == ("missing", True, "me")
    assert item["connect"]["kind"] == "binding"

    snapshot = await _snapshot(conversation_id)

    assert snapshot.failed_physical_run_id == str(run_id)
    assert snapshot.connection is not None
    [shown] = snapshot.connection["requirements"]
    assert "subject_user_id" not in shown
    assert shown["resource"] == {"type": "tool", "id": str(tool.id), "name": tool.name}
    assert (shown["reason"], shown["fixable_by"]) == ("missing", "me")
    assert shown["connect"]["kind"] == "binding"
    assert shown["tool_names"] == [tool.name]
    dumped = snapshot.model_dump(by_alias=True, mode="json")
    assert dumped["connection"] == snapshot.connection
    assert str(TEST_USER_ID) not in str(dumped["connection"])


async def test_without_the_card_flag_the_queued_chat_shows_the_plain_failure(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, executed: list[Any]
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    raised = _resolution_errors(monkeypatch)
    conversation_id, _ = await _queued_chat(db)

    run_id = await _launch_by_worker(conversation_id)

    [error] = raised
    assert isinstance(error, AppError) and error.code == "credential_binding_required"
    assert requirements.connection_error(error) is None  # the flag off attaches nothing

    assert executed == []
    run, queued = await _stored(run_id)
    assert (run.status, run.error_code) == ("failed", "queue_rehydrate_failed")
    assert queued.status == "failed"
    assert requirements.CONNECTION_KEY not in (run.metadata_json or {})
    snapshot = await _snapshot(conversation_id)
    assert snapshot.failed_physical_run_id == str(run_id)
    assert snapshot.connection is None
    assert "connection" not in snapshot.model_dump(by_alias=True, mode="json")


async def test_a_protected_queued_chat_keeps_the_plain_failure_and_no_requirement(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, executed: list[Any]
) -> None:
    raised = _resolution_errors(monkeypatch)
    conversation_id, tool = await _queued_chat(db, protected=True)

    run_id = await _launch_by_worker(conversation_id)

    # The resolver did attach what to connect; the protected conversation does not keep it.
    [error] = raised
    needed = requirements.connection_error(error)
    assert needed is not None and needed.code == "credential_binding_required"
    assert requirements.resources_of(requirements.requirements_of(needed)) == {
        ("tool", str(tool.id))
    }

    assert executed == []
    run, queued = await _stored(run_id)
    assert ADMISSION_METADATA_KEY in (run.metadata_json or {})
    assert (run.status, run.error_code) == ("failed", "queue_rehydrate_failed")
    assert queued.status == "failed"
    assert requirements.CONNECTION_KEY not in (run.metadata_json or {})


@pytest.mark.parametrize("viewable", [True, False])
async def test_someone_elses_kept_connection_shows_what_readiness_shows_the_viewer(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, executed: list[Any], viewable: bool
) -> None:
    """A kept item fixed by another account's connection: the snapshot shows the viewer
    the owner-repair card, with the resource only when they may read the configuration."""
    conversation_id, tool = await _queued_chat(db)
    run_id = await _launch_by_worker(conversation_id)
    run = await db.get_one(ConversationRun, run_id)
    [item] = (run.metadata_json or {})[requirements.CONNECTION_KEY]
    item = {**item, "subject_user_id": str(uuid.uuid4())}
    run.metadata_json = {**(run.metadata_json or {}), requirements.CONNECTION_KEY: [item]}
    await db.commit()
    asked: list[Any] = []

    async def decide(_db: Any, context: Any, agent_id: Any) -> bool:
        asked.append((context.user_id, agent_id))
        return viewable

    monkeypatch.setattr("app.services.ag_ui_snapshot.config_viewable_for", decide)

    snapshot = await _snapshot(conversation_id)

    conversation = await db.get_one(Conversation, conversation_id)
    assert asked == [(OWNER.user_id, conversation.agent_id)]
    assert snapshot.connection is not None
    [shown] = snapshot.connection["requirements"]
    assert (shown["reason"], shown["fixable_by"]) == ("owner_repair", "owner")
    assert shown["connect"]["kind"] == "notify_owner"
    if viewable:
        assert shown["resource"]["id"] == str(tool.id)
        assert shown["tool_names"] == [tool.name]
    else:
        assert shown["resource"] == {"type": "tool", "name": tool.name}
        assert shown["tool_names"] == []
