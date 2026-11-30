"""Bounded compaction archives do not revive older data on retries or policy changes."""

import itertools
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from deepagents.backends import StateBackend
from deepagents.middleware.subagents import SubAgent, create_sub_agent
from langchain_core.messages import AnyMessage, HumanMessage
from langgraph.checkpoint.base.id import uuid6
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime import history_archive_retention
from app.agent_runtime.archive_summarization import chat_archive_build
from app.agent_runtime.history_archive_retention import (
    archive_deadline,
    purge_expired_archive_chunks,
)
from app.agent_runtime.offload_storage import OffloadIdentity, ScopedOffloadBackend
from app.agent_runtime.prepared_run_compile import compile_children, compile_root
from app.agent_runtime.prepared_subagent_catalog import build_prepared_child_catalog
from app.agent_runtime.prepared_task_tool_handler import PreparedStateProjector
from app.agent_runtime.private_chat_summarization import (
    NoArchiveSummarizer,
    private_chat_summarizer,
)
from app.agent_runtime.runtime_config import OrganizationChatConfig
from app.agent_runtime.runtime_subagent_normalization import _with_actor_summarization
from app.guardrails.middleware import RefusalCopySummarizationMiddleware
from tests.agent_runtime.test_archive_summarization import _agent, _input, _Model
from tests.test_executor import _cfg


def test_only_expired_segments_are_unreadable_and_purged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = ScopedOffloadBackend(tmp_path, OffloadIdentity("owner", "thread", "run"), uuid4())
    legacy = backend.archive_compaction("legacy", [HumanMessage("pre-policy")])
    first, second = str(uuid6()), str(uuid6())
    backend.archive_days = 1
    content = [HumanMessage("short-lived")]
    short = backend.archive_compaction(first, content, previous_file_path=legacy)
    backend.archive_days = 3
    latest = backend.archive_compaction(
        second, [HumanMessage("longer-lived")], previous_file_path=short
    )
    original = b"".join(backend.iter_archive_bytes(latest))
    assert (
        b"short-lived" in original and b"longer-lived" in original and b"pre-policy" not in original
    )
    boundary = archive_deadline(first, 1)
    monkeypatch.setattr(
        history_archive_retention, "time", type("Clock", (), {"time": lambda: boundary})
    )
    assert b"short-lived" not in b"".join(backend.iter_archive_bytes(latest))
    assert b"longer-lived" in b"".join(backend.iter_archive_bytes(latest))
    assert not b"".join(backend.iter_archive_bytes(short))
    assert purge_expired_archive_chunks(tmp_path, boundary) == 1
    assert purge_expired_archive_chunks(tmp_path, boundary) == 0
    backend.archive_days = 90  # A retry after a policy increase keeps its original deadline.
    assert backend.archive_compaction(first, content, previous_file_path=legacy) == short
    assert all(b"short-lived" not in f.read_bytes() for f in tmp_path.rglob("*") if f.is_file())
    assert b"pre-policy" in b"".join(backend.iter_archive_bytes(legacy))


@pytest.mark.parametrize("stored", [True, False])
async def test_muting_new_archives_does_not_copy_previous_text_to_markdown(
    tmp_path: Path, stored: bool, caplog: pytest.LogCaptureFixture, recwarn: pytest.WarningsRecorder
) -> None:
    backend = ScopedOffloadBackend(tmp_path, OffloadIdentity("owner", "thread", "run"), uuid4())
    saver = InMemorySaver()
    config: Any = {"configurable": {"thread_id": "thread"}}
    with chat_archive_build(backend, writes_enabled=True, retention_days=1):
        enabled = _agent(backend, saver, stored=stored, archive=None)
    await enabled.ainvoke(_input(1), config)
    await enabled.ainvoke(_input(2), config)
    state = (await enabled.aget_state(config)).values
    first = state["_summarization_event"]["file_path"]
    assert b"word" in b"".join(backend.iter_archive_bytes(first))
    with chat_archive_build(backend, writes_enabled=False, retention_days=3):
        disabled = _agent(backend, saver, stored=stored, archive=None)
    await disabled.ainvoke(_input(3), config)
    await disabled.ainvoke(_input(4), config)
    state = (await disabled.aget_state(config)).values
    assert not state["_summarization_event"].get("file_path")
    assert "saved to" not in state["_summarization_event"]["summary_message"].content
    assert "Offloading conversation history" not in caplog.text
    assert not any("Offloading conversation history" in str(w.message) for w in recwarn)
    assert not list(tmp_path.rglob("session_*.md"))  # noqa: ASYNC240
    with chat_archive_build(backend, writes_enabled=True, retention_days=2):
        reenabled = _agent(backend, saver, stored=stored, archive=None)
    await reenabled.ainvoke(_input(5), config)
    state = (await reenabled.aget_state(config)).values
    newest = b"".join(backend.iter_archive_bytes(state["_summarization_event"]["file_path"]))
    assert b"turn-1" not in newest and b"turn-4" in newest


def test_config_copy_retains_organization_retention() -> None:
    org = OrganizationChatConfig(**vars(_cfg()), archive_days=7)
    assert replace(org, checkpoint_id="restored").archive_days == 7


async def test_prepared_and_scoped_child_summarizers_skip_raw_and_media_files(
    tmp_path: Path,
) -> None:
    model = _Model(messages=itertools.cycle(["summary"]))
    scoped = ScopedOffloadBackend(tmp_path, OffloadIdentity("owner", "thread", "run"), uuid4())
    with chat_archive_build(scoped, writes_enabled=True, retention_days=7):
        child = scoped.for_actor(uuid4())
        middleware = _with_actor_summarization([], model=model, backend=child)
    assert len(middleware) == 1 and isinstance(middleware[0], NoArchiveSummarizer)
    backend = Mock(spec=StateBackend)
    # Prepared root and children use this same backend-free offload implementation.
    for summarizer in (private_chat_summarizer(model, backend), middleware[0]):
        messages: list[AnyMessage] = [
            HumanMessage(
                content=[
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,Ynl0ZXM="}}
                ]
            )
        ]
        rewritten, failed = await summarizer._aoffload_inline_media(backend, messages)
        assert failed == 0 and "Inline media omitted" in str(rewritten[0].content)
        path = await summarizer._aoffload_to_backend(backend, rewritten, "thread")
        assert path == ""
        assert "saved to" not in str(
            summarizer._build_new_messages_with_path("summary", path)[0].content
        )
        assert not backend.mock_calls


async def test_prepared_compilation_suppresses_raw_files_in_root_and_child_graphs() -> None:
    model = _Model(messages=itertools.cycle(["summary"]))
    model.profile = {"max_input_tokens": 12_000}
    catalog = build_prepared_child_catalog(
        [], model=model, tools=[], permissions=None, stored_policy={}
    )
    common: dict[str, Any] = {
        "backend": StateBackend(),
        "projector": PreparedStateProjector(),
        "admission_factory": Mock(),
        "skills": None,
        "interrupt_on": None,
        "private_summary_history": True,
    }
    child_stacks = []

    def capture_child(spec: SubAgent, **_: Any) -> Any:
        child_stacks.append(spec.get("middleware") or [])
        return create_sub_agent(spec)

    runnables, _ = compile_children(
        catalog, guards=None, compile_child=capture_child, parent_middleware=[], **common
    )
    assert child_stacks
    for stack in child_stacks:
        summaries = [m for m in stack if m.name == "SummarizationMiddleware"]
        # Wrapped in place so it reads refused turns as placeholders (A2).
        assert len(summaries) == 1 and isinstance(summaries[0], RefusalCopySummarizationMiddleware)
        assert isinstance(summaries[0].inner, NoArchiveSummarizer)
    graph = compile_root(
        model=model,
        tools=[],
        system_prompt="test",
        catalog=catalog,
        runnables=runnables,
        app_middleware=[],
        checkpointer=InMemorySaver(),
        memory=None,
        **common,
    )
    config: Any = {"configurable": {"thread_id": "lease"}}
    await graph.ainvoke(_input(1), config)
    await graph.ainvoke(_input(2), config)
    state = (await graph.aget_state(config)).values
    assert state["_summarization_event"]["file_path"] == ""
    assert not state.get("files")
