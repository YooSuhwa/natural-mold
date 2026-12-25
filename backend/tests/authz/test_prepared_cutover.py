"""Rollback of accepted work and durable output from non-chat leases."""

from collections import Counter
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_api import prepared_execution, runtime_service
from app.agent_runtime import (
    agent_stream_runner,
    checkpointer,
)
from app.agent_runtime import (
    langgraph_agent_stream_runner as runner,
)
from app.agent_runtime.prepared_run_registry import LEASE_MISSING, get_prepared_run_registry
from app.config import settings
from app.models.conversation import Conversation
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.services import conversation_run_queue_service as queue
from app.services import conversation_run_queue_worker as worker
from app.services import prepared_conversation_start
from app.services.conversation_run_prepared_recovery import terminalize_orphaned_prepared_runs
from app.services.thread_branch_service import build_fork_overwrite_input
from tests.authz import prepared_agent_api_testkit as api_kit
from tests.authz import prepared_entry_testkit as ekit
from tests.authz import prepared_materialization_testkit as kit
from tests.authz import prepared_queue_testkit as queue_kit
from tests.authz import prepared_trigger_testkit as trigger_kit
from tests.conftest import TestSession


async def test_rollback_pauses_the_next_input_after_worker_loss(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness, _, run_id, lost, _ = await queue_kit.paired_then_lost(db, tmp_path, monkeypatch)
    try:
        monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
        conversation_id = harness.seeded.request.conversation_id
        pending = await queue.enqueue_input(
            db,
            conversation_id=conversation_id,
            context=harness.seeded.graph.context,
            client_request_id="next-request",
            source="chat",
            input_payload=queue_kit.PAYLOAD,
            attachment_ids=[],
            checkpoint_id=None,
            priority=0,
        )
        run = await db.get(ConversationRun, run_id, populate_existing=True)
        assert run is not None
        run.heartbeat_at = utc_now_naive() - timedelta(days=1)
        await db.commit()
        assert await worker.recover_conversation_queue() == 0
        await db.refresh(pending)
        parent = await db.get(Conversation, conversation_id, populate_existing=True)
        assert parent is not None and parent.queue_paused
        assert pending.status == "pending" and pending.run_id is None
        assert kit.SENDS == [] and harness.prepare_agent_calls == 0
    finally:
        await lost.terminalize(run_id)


@pytest.mark.parametrize("cancel", [False, True])
async def test_api_orphan_keeps_the_same_envelope_and_finishes_after_rollback(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    api_kit.enable(monkeypatch)
    api = await api_kit.seed_api_run(db, tmp_path, monkeypatch)
    prepared = await prepared_execution.materialize_api_run(api.execution, "invoke")
    assert prepared is not None
    run_id = api.execution.conversation_run_id
    if cancel:
        from app.services.conversation_run_state import request_cancel_run

        run = await db.get_one(ConversationRun, run_id, populate_existing=True)
        await request_cancel_run(db, run, reason="stop")
        await db.commit()
    await get_prepared_run_registry().terminalize(run_id)
    api_kit.enable(monkeypatch, False)
    for expected in ([run_id], []):
        assert (
            await terminalize_orphaned_prepared_runs(
                session_factory=TestSession, stale_before=utc_now_naive()
            )
            == expected
        )
    state = await api_kit.rows(api)
    [envelope] = state.envelopes
    assert envelope.public_id == api.execution.public_run_id
    if cancel:
        assert envelope.status == "canceled" and state.run.cancellation_acknowledged_at
    else:
        assert envelope.status == "failed" and envelope.error_code == LEASE_MISSING
    assert envelope.finished_at == state.run.completed_at and envelope.finished_at is not None
    assert kit.SENDS == []


@pytest.mark.parametrize("entry", ["api", "trigger"])
async def test_invoke_output_survives_lease_cleanup(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    storage = tmp_path / "artifacts"
    monkeypatch.setattr(settings, "artifact_storage_dir", str(storage))
    base = tmp_path / ("runs" if entry == "trigger" else "prepared-api")
    original = agent_stream_runner.execute_prepared_agent_invoke

    async def write(cfg: Any, handle: Any, **kwargs: Any) -> str:
        answer = await original(cfg, handle, **kwargs)
        out = base / str(handle.binding.run_id) / "output"
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.txt").write_text("result")
        return answer

    monkeypatch.setattr(agent_stream_runner, "execute_prepared_agent_invoke", write)
    if entry == "trigger":
        seed = await trigger_kit.seed_trigger(db)
        trigger_kit.install(monkeypatch, tmp_path, seed, {seed.root_model: [AIMessage("done")]})
        result = await trigger_kit.execute(seed)
        assert result is not None and result.status == "success"
        run_id = result.conversation_run_id
    else:
        api_kit.enable(monkeypatch)
        api = await api_kit.seed_api_run(db, tmp_path, monkeypatch)
        assert await runtime_service.execute_owned_wait(api.execution) == "done"
        run_id = api.execution.conversation_run_id
    assert not (base / str(run_id)).exists()
    [key] = (
        await db.scalars(
            select(ArtifactVersion.object_key)
            .join(ConversationArtifact, ConversationArtifact.id == ArtifactVersion.artifact_id)
            .where(ConversationArtifact.assistant_msg_id == str(run_id))
        )
    ).all()
    assert (storage / key).read_text() == "result"


@pytest.mark.parametrize("source", ["edit", "regenerate", "resume"])
async def test_rollback_keeps_the_prepared_branch_or_approval(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    resume = source == "resume"
    reply = (
        AIMessage("", tool_calls=[{"name": "lookup", "args": {}, "id": "call"}])
        if resume
        else AIMessage("first")
    )
    harness = await ekit.setup(db, tmp_path, monkeypatch, [reply])
    first = await ekit.run_through_worker(
        harness,
        harness.seeded.run_id,
        await ekit.entry_cfg(harness),
        queue_kit.PAYLOAD,
        runner.execute_agent_stream_langgraph,
    )
    assert first.status == ("interrupted" if resume else "completed")
    assert first.runtime_materialized_at is not None
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    thread = str(harness.seeded.request.conversation_id)
    saver = checkpointer.get_checkpointer()
    head = await saver.aget_tuple({"configurable": {"thread_id": thread}})
    assert head is not None and head.parent_config is not None
    checkpoint = (
        None if resume else str(head.parent_config.get("configurable", {})["checkpoint_id"])
    )
    payload: Any = {"decisions": [{"type": "approve"}]}
    if checkpoint:
        payload = await build_fork_overwrite_input(
            saver, thread, checkpoint, append=[HumanMessage("edited")] if source == "edit" else []
        )
    received: list[Any] = []

    async def stream(cfg: Any, *, stream_input: Any, **kwargs: Any) -> AsyncIterator[str]:
        received.append((cfg.checkpoint_id, stream_input.resume if resume else stream_input))
        yield ""

    monkeypatch.setattr(runner, "_run_langgraph_agent_stream", stream)
    row = await ekit.run_through_worker(
        harness,
        await ekit.queued_run(harness, source=source),
        await ekit.entry_cfg(harness, checkpoint_id=checkpoint),
        payload,
        runner.resume_agent_stream_langgraph if resume else runner.execute_agent_stream_langgraph,
        moldy_source=source,
    )
    assert row.status == "completed" and row.runtime_materialized_at is None
    assert received == [(checkpoint, payload)]
    assert [harness.seeded.root_model] == kit.SENDS and harness.server.calls == 0


async def test_rollback_accepts_unmarked_queued_input_once(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness, input_id = await queue_kit.queue_harness(db, tmp_path, monkeypatch)
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    received: list[Any] = []

    async def stream(cfg: Any, *, stream_input: Any, **kwargs: Any) -> AsyncIterator[str]:
        received.append(stream_input)
        yield ""

    monkeypatch.setattr(runner, "_run_langgraph_agent_stream", stream)
    conversation_id = harness.seeded.request.conversation_id
    claimed = await worker.dispatch_next_for_conversation(conversation_id)
    assert claimed is not None and claimed.id == input_id and claimed.run_id
    row = await queue_kit.await_run(claimed.run_id)
    assert row.status == "completed" and row.runtime_materialized_at is None
    assert await worker.dispatch_next_for_conversation(conversation_id) is None
    assert received == [queue_kit.PAYLOAD] and kit.SENDS == []


@pytest.mark.parametrize(
    "tool", ["past_conversations", "conversation_messages", "workflow_tools", "async_subagents"]
)
async def test_live_chat_tools_remain_available_before_the_marker(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    harness = await ekit.setup(db, tmp_path, monkeypatch, [AIMessage("unused")])
    fallbacks: Counter[str] = Counter()
    monkeypatch.setattr(prepared_conversation_start, "FALLBACKS", fallbacks)
    cfg = await ekit.entry_cfg(harness)
    value: Any = True if tool in ("past_conversations", "conversation_messages") else ("target",)
    setattr(cfg, tool, value)
    received: list[Any] = []

    async def stream(config: Any, **kwargs: Any) -> AsyncIterator[str]:
        received.append(getattr(config, tool))
        yield ""

    monkeypatch.setattr(runner, "_run_langgraph_agent_stream", stream)
    row = await ekit.run_through_worker(
        harness,
        harness.seeded.run_id,
        cfg,
        queue_kit.PAYLOAD,
        runner.execute_agent_stream_langgraph,
    )
    assert row.status == "completed" and row.runtime_materialized_at is None
    assert received == [value] and not harness.leases and not kit.SENDS
    assert fallbacks == {"live_chat_tools": 1}


@pytest.mark.parametrize("path", ["trigger", "api", "workflow"])
async def test_the_answer_to_an_unattended_run_resumes_it_outside_a_lease(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """A lease would rebuild the run as a chat, without the files it made or its file rule."""
    harness = await ekit.setup(db, tmp_path, monkeypatch, [AIMessage("unused")])
    cfg = await ekit.entry_cfg(harness)
    cfg.run_path = path  # type: ignore[assignment]
    received: list[str] = []

    async def stream(config: Any, **kwargs: Any) -> AsyncIterator[str]:
        received.append(config.run_path)
        yield ""

    monkeypatch.setattr(runner, "_run_langgraph_agent_stream", stream)
    row = await ekit.run_through_worker(
        harness,
        harness.seeded.run_id,
        cfg,
        queue_kit.PAYLOAD,
        runner.execute_agent_stream_langgraph,
    )
    assert row.status == "completed" and row.runtime_materialized_at is None
    assert received == [path] and not harness.leases and not kit.SENDS
