"""Tool connection card, step 1-1, resume scope on the queue launch and the prepared lease.

A resume continues calls planned with its first run's tools. On both paths:

* an optional tool the first run already started without, still unconnected, stays out:
  the resume starts without it;
* an optional tool the first run had, now unconnected, fails the resume with
  ``credential_binding_required`` as before instead of silently disappearing.

The queue launch (``_launch_claimed_input``) is driven by the run worker on a stored resume
command; the prepared lease (``PreparedRunResolver``) by the chat worker's own start with
the lease on. Tool resolution is real (planner, credential resolver, ``build_tools_config``);
only the LLM key lookup and the execution (executor, lease model and MCP discovery) are
stubbed.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncGenerator, Iterator
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import event_names, prepared_run_inputs
from app.agent_runtime.langgraph_agent_stream_runner import resume_agent_stream_langgraph
from app.agent_runtime.runtime_config import PreparedRunLease
from app.agent_runtime.streaming import format_sse
from app.authz.org_context import OrgContext
from app.config import settings
from app.conversation_runs import site
from app.conversation_runs.commands import LEGACY_METADATA, store_respond
from app.conversation_runs.jobs import enqueue_stored_run
from app.conversation_runs.site import RUN_JOB
from app.credentials import connection_requirements as requirements
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.jobs import registry
from app.jobs.worker import Worker
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.memory import UserMemorySettings
from app.models.tool import AgentToolLink, Tool
from app.services import (
    agent_execution_runtime,
    conversation_run_queue_worker,
    conversation_run_worker,
    prepared_conversation_executor,
    prepared_conversation_start,
)
from app.services import conversation_stream_service as stream_service
from app.services.conversation_run_creation import create_run
from app.services.conversation_run_owned_start import prepare_owned_start
from app.services.prepared_conversation_start import PreparedStartError, release_unclaimed
from tests.authz import prepared_adapter_testkit as akit
from tests.authz import prepared_materialization_testkit as kit
from tests.authz.g03_support import approval_payload, seed_conversation, seed_interrupted
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession

INTERRUPT = "stored-approval"
DECISIONS = {"decisions": [{"type": "approve"}, {"type": "approve"}]}


@pytest.fixture(autouse=True)
def _card_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)

    async def llm_key(*_a: object, **_k: object) -> str:
        return "sk-fixture"

    monkeypatch.setattr(stream_service, "resolve_llm_api_key_for_agent", llm_key)


def _ids(configs: list[dict[str, Any]]) -> set[str]:
    return {str(config.get("tool_id")) for config in configs}


async def _tools(db: AsyncSession, agent: Agent, context: OrgContext) -> tuple[Tool, Tool]:
    """A required tool that needs no connection (every run keeps it) and an optional
    per-user tool the caller never connected, both the caller's own."""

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
    db: AsyncSession, conversation_id: uuid.UUID, user: CurrentUser, context: OrgContext
) -> list[dict[str, Any]]:
    """What a first start of this conversation leaves out (real resolution, no scope)."""
    cfg = await stream_service.resolve_agent_context(db, conversation_id, user, context=context)
    return list(cfg.connection_skipped)


def _user() -> CurrentUser:
    return CurrentUser(id=TEST_USER_ID, email="test@test.com", name="Test")


# Queue launch (conversation_run_queue_launch._launch_claimed_input) ----------------------


@pytest.fixture
def queue_worker(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    saved = dict(registry._TYPES)
    site.forget_workers()
    conversation_run_worker.reset_run_task_registry_for_tests(
        conversation_run_worker.RunTaskRegistry(worker_instance_id="this-process")
    )
    monkeypatch.setattr("app.services.conversation_stream_service.async_session", TestSession)
    monkeypatch.setattr("app.services.conversation_run_worker.async_session", TestSession)
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    yield
    site.serve_runs(False)
    registry._TYPES.clear()
    registry._TYPES.update(saved)


def _resume_executor(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The worker's legacy resume executor: records its config, answers, stores events."""
    seen: list[Any] = []

    async def executor(cfg: Any, payload: Any, **kwargs: Any) -> AsyncGenerator[str, None]:
        seen.append(cfg)
        run_id = kwargs["run_id"]
        events = [
            {"id": f"{run_id}-1", "event": event_names.MESSAGE_START, "data": {"id": run_id}},
            {
                "id": f"{run_id}-2",
                "event": event_names.MESSAGE_END,
                "data": {"content": "resumed", "usage": {}, "status": "completed"},
            },
        ]
        for event in events:
            kwargs["broker"].publish_nowait(event)
            kwargs["trace_sink"].append(event)
            await kwargs["persist_callback"]([event])
            yield format_sse(event["event"], event["data"], event_id=event["id"])

    monkeypatch.setattr(conversation_run_queue_worker, "resume_agent_stream", executor)
    return seen


async def _queued_resume(
    db: AsyncSession, conversation: Conversation
) -> tuple[uuid.UUID, uuid.UUID]:
    """An interrupted first run and its resume, handed to the run worker as a stored
    command: ``(first run id, resume run id)``."""
    assert conversation.agent_id is not None
    parent_id = await seed_interrupted(db, conversation, approval_payload(), iid=INTERRUPT)
    scope = unit_context(TEST_USER_ID)
    run = await create_run(
        db,
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        context=scope,
        source="resume",
        input_preview=None,
        parent_run_id=parent_id,
        interrupt_id=INTERRUPT,
        metadata=LEGACY_METADATA,
    )
    await store_respond(db, scope, run, params={"interrupt_id": INTERRUPT, "response": DECISIONS})
    await enqueue_stored_run(db, scope, run.id)
    await db.commit()
    return parent_id, run.id


async def _first_run_stored(
    db: AsyncSession, first_id: uuid.UUID, left_out: list[dict[str, Any]]
) -> None:
    """The first run's start kept what it left out on the run."""
    first = await db.get_one(ConversationRun, first_id)
    first.metadata_json = {**(first.metadata_json or {}), requirements.SKIPPED_KEY: left_out}
    await db.commit()


async def _work_once() -> None:
    worker = Worker(worker_id="runs-1", concurrency=2, maker=TestSession, types=(RUN_JOB,))
    await worker._beat_worker()
    site.forget_workers()
    assert await worker.run_once() == 1
    await worker.drain()


async def _stored(run_id: uuid.UUID) -> tuple[ConversationRun, ConversationRunInput]:
    async with TestSession() as fresh:
        run = await fresh.get(ConversationRun, run_id)
        queued = await fresh.scalar(
            select(ConversationRunInput).where(ConversationRunInput.run_id == run_id)
        )
    assert run is not None and queued is not None
    return run, queued


async def test_a_queued_resume_stays_without_what_its_first_run_left_out(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, queue_worker: None
) -> None:
    seen = _resume_executor(monkeypatch)
    conversation = await seed_conversation(db)
    agent = await db.get_one(Agent, conversation.agent_id)
    kept, optional = await _tools(db, agent, unit_context(TEST_USER_ID))
    first_id, run_id = await _queued_resume(db, conversation)
    left_out = await _first_run_left_out(db, conversation.id, _user(), unit_context(TEST_USER_ID))
    assert requirements.resources_of(left_out) == {("tool", str(optional.id))}
    await _first_run_stored(db, first_id, left_out)

    await _work_once()

    [cfg] = seen
    assert _ids(cfg.tools_config) == {str(kept.id)}
    run, queued = await _stored(run_id)
    assert (run.status, run.error_code) == ("completed", None)
    assert queued.status != "failed"
    assert requirements.resources_of((run.metadata_json or {}).get(requirements.SKIPPED_KEY)) == {
        ("tool", str(optional.id))
    }


async def test_a_queued_resume_fails_when_a_tool_its_first_run_had_lost_its_connection(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    queue_worker: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    seen = _resume_executor(monkeypatch)
    conversation = await seed_conversation(db)
    agent = await db.get_one(Agent, conversation.agent_id)
    await _tools(db, agent, unit_context(TEST_USER_ID))
    # The first run had every tool: it left nothing out.
    first_id, run_id = await _queued_resume(db, conversation)
    await _first_run_stored(db, first_id, [])

    with caplog.at_level(logging.WARNING, logger="app.services.conversation_run_queue_worker"):
        await _work_once()

    assert seen == []
    run, queued = await _stored(run_id)
    # The launch keeps the connection code and what to connect for the card (1-5).
    assert (run.status, run.error_code) == ("failed", "credential_binding_required")
    assert queued.status == "failed"
    assert (run.metadata_json or {}).get(requirements.CONNECTION_KEY)
    causes = [
        record.exc_info[1]
        for record in caplog.records
        if record.getMessage().startswith("queued input rehydration failed")
        and record.exc_info is not None
    ]
    assert [getattr(cause, "code", None) for cause in causes] == ["credential_binding_required"]


# Prepared lease (prepared_run_adapter.PreparedRunResolver) -------------------------------


@dataclass
class PreparedCase:
    seeded: akit.Seeded
    kept: Tool
    optional: Tool


@dataclass
class Lease:
    """The prepared lease seams: the scripted model and every lease built."""

    factory: kit.ScriptedFactory
    built: list[PreparedRunLease]


@pytest.fixture
def lease_on(
    monkeypatch: pytest.MonkeyPatch, concurrent_sqlite_sessions: None, tmp_path: Path
) -> Lease:
    """The prepared lease with a scripted model and fake MCP discovery. Own SQLite
    transactions (no ``db`` fixture): the lease's sessions must not roll the test's back."""
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", True)
    monkeypatch.setattr(conversation_run_worker, "async_session", TestSession)
    monkeypatch.setattr("app.services.conversation_stream_service.async_session", TestSession)
    kit.fresh_registry(monkeypatch)
    akit.patch_keys(monkeypatch)
    lease = Lease(kit.ScriptedFactory({}), [])
    monkeypatch.setattr(prepared_run_inputs, "materializer_seams", lambda: kit.seams(lease.factory))
    root = tmp_path / "prepared-runs"
    for module in (prepared_conversation_start, prepared_conversation_executor):
        monkeypatch.setattr(module, "prepared_run_root", lambda: root)
    materialize = agent_execution_runtime.materialize_prepared_execution

    async def capture(*args: Any, **kwargs: Any) -> PreparedRunLease:
        built = await materialize(*args, **kwargs)
        lease.built.append(built)
        return built

    monkeypatch.setattr(agent_execution_runtime, "materialize_prepared_execution", capture)
    return lease


async def _prepared_resume(*, first_left_out: bool) -> PreparedCase:
    """A queued resume run of a leasable agent whose interrupted first run left the
    optional tool out (``first_left_out``) or had every tool."""
    async with TestSession() as db:
        seeded = await akit.seed(db, with_child=False)
        # Memory tools are not leasable: the lease needs the caller's memory writes off.
        db.add(UserMemorySettings(user_id=seeded.graph.context.user_id, memory_write_policy="off"))
        conversation_id = seeded.graph.conversation_ids[0]
        agent = await db.get_one(Agent, seeded.graph.agent_id)
        kept, optional = await _tools(db, agent, seeded.graph.context)
        left_out = await _first_run_left_out(db, conversation_id, seeded.user, seeded.graph.context)
        assert requirements.resources_of(left_out) == {("tool", str(optional.id))}
        first = ConversationRun(
            conversation_id=conversation_id,
            agent_id=agent.id,
            user_id=seeded.user.id,
            source="chat",
            status="interrupted",
            is_active=False,
            interrupt_id=INTERRUPT,
            metadata_json={requirements.SKIPPED_KEY: left_out if first_left_out else []},
        )
        db.add(first)
        await db.flush()
        run = await db.get_one(ConversationRun, seeded.run_id)
        run.source, run.parent_run_id, run.interrupt_id = "resume", first.id, INTERRUPT
        await db.commit()
    return PreparedCase(seeded, kept, optional)


async def _prepared_start(seeded: akit.Seeded) -> Any:
    """The chat worker's own start of the resume run, with the lease on."""
    conversation_id = seeded.graph.conversation_ids[0]
    async with TestSession() as db:
        # The configuration handed to the start. The lease resolves the run's tools again
        # on its own, under the resume scope, so this input does not decide the outcome.
        cfg = await stream_service.resolve_agent_context(
            db, conversation_id, seeded.user, context=seeded.graph.context
        )
    start, _, _ = await prepare_owned_start(
        run_id=seeded.run_id,
        conversation_id=conversation_id,
        cfg=cfg,
        user=seeded.user,
        input_payload=DECISIONS,
        moldy_source="resume",
        executor_fn=resume_agent_stream_langgraph,
        attachment_ids=None,
        config_transform=None,
        worker_instance_id="resume-worker",
        started_at=monotonic(),
        recovery_fence=None,
    )
    return start


async def test_a_prepared_resume_stays_without_what_its_first_run_left_out(
    lease_on: Lease,
) -> None:
    case = await _prepared_resume(first_left_out=True)
    lease_on.factory.scripts = {case.seeded.root_model: [AIMessage(content="resumed")]}

    start = await _prepared_start(case.seeded)

    assert start.started and start.binding is not None
    # The lease the resume streams: its tools are the ones the run carries.
    [lease] = lease_on.built
    assert f"root/{case.kept.name}" in lease.tool_access
    assert not any(path.endswith(f"/{case.optional.name}") for path in lease.tool_access)
    async with TestSession() as fresh:
        stored = await fresh.get(ConversationRun, case.seeded.run_id)
        assert stored is not None and stored.status == "running"
        skipped = (stored.metadata_json or {}).get(requirements.SKIPPED_KEY)
    assert requirements.resources_of(skipped) == {("tool", str(case.optional.id))}
    await release_unclaimed(start)


async def test_a_prepared_resume_fails_when_a_tool_its_first_run_had_lost_its_connection(
    lease_on: Lease,
) -> None:
    case = await _prepared_resume(first_left_out=False)
    lease_on.factory.scripts = {case.seeded.root_model: []}

    with pytest.raises(PreparedStartError) as caught:
        await _prepared_start(case.seeded)

    cause = caught.value.__cause__
    assert isinstance(cause, AppError) and cause.code == "credential_binding_required"
    assert lease_on.built == []
    async with TestSession() as fresh:
        stored = await fresh.get(ConversationRun, case.seeded.run_id)
        assert stored is not None and stored.status == "queued"
