from __future__ import annotations

import itertools
from contextlib import nullcontext
from contextvars import copy_context
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec
from uuid import uuid4

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime import checkpointer, history_archive, runtime_component_builder
from app.agent_runtime.archive_summarization import (
    ArchiveSummarizationMiddleware,
    chat_archive_build,
    chat_archive_writes_for,
)
from app.agent_runtime.offload_storage import OffloadIdentity, ScopedOffloadBackend
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.runtime_config import RuntimeComponents
from app.agent_runtime.runtime_policy import resolve_runtime_policy
from app.config import settings
from app.guardrails.middleware import RefusalCopySummarizationMiddleware
from tests.test_executor import _cfg


class _Model(GenericFakeChatModel):
    def bind_tools(self, tools: Any, **kwargs: Any) -> _Model:
        return self


def _agent(
    backend: ScopedOffloadBackend,
    saver: InMemorySaver,
    *,
    stored: bool,
    archive: bool | None,
    model: _Model | None = None,
) -> Any:
    model = model or _Model(messages=itertools.cycle(["비교한 결과"]))
    model.profile = {"max_input_tokens": 12_000}
    policy = (
        resolve_runtime_policy(
            {
                "version": 1,
                "filesystem": {"mode": "artifact_write"},
                "todo": {"enabled": True},
                "summarization": {"mode": "auto"},
            }
        )
        if stored
        else None
    )
    with (
        chat_archive_build(backend, writes_enabled=archive)
        if archive is not None
        else nullcontext()
    ):
        return build_agent(
            model,
            [],
            "정확하게 답하세요.",
            backend=backend,
            checkpointer=saver,
            runtime_policy=policy,
        )


def _input(turn: int) -> dict[str, list[HumanMessage]]:
    return {
        "messages": [
            HumanMessage(
                id=f"turn-{turn}",
                content=f"원문-{turn}\n" + "word " * 4400,
                additional_kwargs={"original": f"조건 {turn}번 🌱"},
            )
        ]
    }


@pytest.mark.parametrize("stored", [False, True])
async def test_real_root_checkpoints_restore_after_save_failure_on_both_policies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: bool
) -> None:
    backend = ScopedOffloadBackend(tmp_path, OffloadIdentity("owner", "thread", "run"), uuid4())
    agent = _agent(backend, InMemorySaver(), stored=stored, archive=True)
    config: Any = {"configurable": {"thread_id": "thread"}}
    await agent.ainvoke(_input(1), config)
    original_write = history_archive.atomic_write_new_or_equal
    chunk_writes: list[Path] = []
    monkeypatch.setattr(history_archive, "CHUNK_BYTES", 4096)

    def fail_third(path: Path, content: bytes) -> None:
        chunk_writes.append(path)
        if len(chunk_writes) == 3:
            raise OSError("archive storage offline")
        original_write(path, content)

    with monkeypatch.context() as fault:
        fault.setattr(history_archive, "atomic_write_new_or_equal", fail_third)
        with pytest.raises(OSError, match="archive storage offline"):
            await agent.ainvoke(_input(2), config)
    assert len(chunk_writes) == 3
    state = await agent.aget_state(config)
    assert not state.values.get("_summarization_event")
    assert sum(isinstance(m, AIMessage) for m in state.values["messages"]) == 1

    await agent.ainvoke(None, config)
    await agent.ainvoke(_input(3), config)
    state = await agent.aget_state(config)
    event = state.values["_summarization_event"]
    originals = state.values["messages"][: event["cutoff_index"]]
    expected = b"".join(m.model_dump_json().encode() + b"\n" for m in originals)
    assert event["file_path"].startswith(f"{backend.artifacts_root}/conversation_history/archive_")
    assert b"".join(backend.iter_archive_bytes(event["file_path"])) == expected


async def test_disabled_writes_then_reenabled_preserve_exact_checkpoint_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = ScopedOffloadBackend(tmp_path, OffloadIdentity("owner", "thread", "run"), uuid4())
    saver = InMemorySaver()
    config: Any = {"configurable": {"thread_id": "thread"}}
    enabled = _agent(backend, saver, stored=True, archive=True)
    await enabled.ainvoke(_input(1), config)
    await enabled.ainvoke(_input(2), config)
    first = (await enabled.aget_state(config)).values["_summarization_event"]["file_path"]
    first_data = b"".join(backend.iter_archive_bytes(first))

    disabled = _agent(backend, saver, stored=True, archive=False)
    with monkeypatch.context() as no_writes:
        no_writes.setattr(
            backend, "archive_compaction", lambda *a, **k: pytest.fail("archive write")
        )
        await disabled.ainvoke(_input(3), config)
        await disabled.ainvoke(_input(4), config)
        state = (await disabled.aget_state(config)).values
        legacy = state["_summarization_event"]["file_path"]
        assert legacy.rsplit("/", 1)[-1].startswith("session_")
        rendered = backend.read(legacy)
        assert rendered.file_data and rendered.error is None
        text = rendered.file_data["content"]
        assert all(f"원문-{turn}" in text for turn in (1, 2, 3))
        assert b"".join(backend.iter_archive_bytes(first)) == first_data

    await enabled.ainvoke(_input(5), config)
    state = (await enabled.aget_state(config)).values
    latest = state["_summarization_event"]
    expected = b"".join(
        m.model_dump_json().encode() + b"\n" for m in state["messages"][: latest["cutoff_index"]]
    )
    assert b"".join(backend.iter_archive_bytes(latest["file_path"])) == expected


@pytest.mark.parametrize("stored", [False, True])
def test_archiving_only_replaces_trusted_root_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: bool
) -> None:
    backend = ScopedOffloadBackend(tmp_path, OffloadIdentity("owner", "thread", "run"), uuid4())
    captured = MagicMock()
    monkeypatch.setattr(runtime_component_builder, "create_deep_agent", captured)
    for mode in (True, False, None):
        _agent(backend, InMemorySaver(), stored=stored, archive=mode)
        args = captured.call_args.kwargs
        root = [
            m.inner
            for m in args["middleware"]
            if isinstance(m, RefusalCopySummarizationMiddleware)
            and isinstance(m.inner, ArchiveSummarizationMiddleware)
        ]
        assert [m.writes_archives for m in root] == ([] if mode is None else [mode])
        assert args["subagents"]
        for child in args["subagents"]:
            assert all(
                not isinstance(getattr(m, "inner", m), ArchiveSummarizationMiddleware)
                for m in child["middleware"]
            )


@pytest.mark.parametrize(
    ("enabled", "owner", "path", "trigger", "expected"),
    [
        (True, "owner", "chat", False, True),
        (False, "owner", "chat", False, False),
        (True, None, "chat", False, None),
        (True, "owner", "api", False, None),
        (True, "owner", "chat", True, None),
    ],
)
async def test_archive_selection_preserves_the_patched_builder_contract(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    enabled: bool,
    owner: str | None,
    path: str,
    trigger: bool,
    expected: bool | None,
) -> None:
    backend = ScopedOffloadBackend(tmp_path, OffloadIdentity("owner", "conv", "run"), uuid4())
    child = backend.for_actor(uuid4())
    components = RuntimeComponents(
        model_candidates=[],
        model=MagicMock(),
        tools=[],
        middleware=[],
        system_prompt="test",
        skills_sources=None,
        backend=backend,
        memory_sources=None,
        permissions=[],
        interrupt_on=None,
    )
    monkeypatch.setattr(settings, "chat_archive_writes_enabled", enabled)
    monkeypatch.setattr(checkpointer, "get_checkpointer", MagicMock())
    monkeypatch.setattr(
        runtime_component_builder, "_prepare_runtime_components", AsyncMock(return_value=components)
    )

    def compile_agent(*args: object, **kwargs: object) -> object:
        assert kwargs["backend"] is backend
        assert chat_archive_writes_for(backend) is expected
        assert chat_archive_writes_for(child) is None
        return copy_context()

    compiler = create_autospec(build_agent, side_effect=compile_agent)
    monkeypatch.setattr(runtime_component_builder, "build_agent", compiler)
    inherited, _, _ = await runtime_component_builder._prepare_agent(
        _cfg(run_path=path, archive_owner_user_id=owner),
        messages_history=[],
        is_trigger_mode=trigger,
        run_id=str(uuid4()),
    )
    compiler.assert_called_once()
    assert chat_archive_writes_for(backend) is None
    assert inherited.run(chat_archive_writes_for, backend) is None


async def test_a_refused_request_is_archived_as_its_placeholder(tmp_path: Path) -> None:
    from app.guardrails.history import REFUSED_INPUT_TEXT, REFUSED_INPUTS

    backend = ScopedOffloadBackend(tmp_path, OffloadIdentity("owner", "thread", "run"), uuid4())
    agent = _agent(backend, InMemorySaver(), stored=True, archive=True)
    config: Any = {"configurable": {"thread_id": "thread"}}
    await agent.ainvoke(_input(1), config)
    notice = AIMessage(content="거부 안내", response_metadata={REFUSED_INPUTS: ["turn-1"]})
    await agent.aupdate_state(config, {"messages": [notice]})

    await agent.ainvoke(_input(2), config)
    await agent.ainvoke(_input(3), config)

    state = (await agent.aget_state(config)).values
    archived = b"".join(backend.iter_archive_bytes(state["_summarization_event"]["file_path"]))
    assert "원문-1".encode() not in archived
    assert REFUSED_INPUT_TEXT.encode() in archived
    assert state["messages"][0].content.startswith("원문-1")


class _Recording(_Model):
    sent: list[str] = []

    async def _agenerate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        self.sent.append("\n".join(str(m.content) for m in messages))
        return await super()._agenerate(messages, *args, **kwargs)


@pytest.mark.parametrize("archive", [True, False, None])
async def test_the_summary_model_never_reads_a_refused_request(
    tmp_path: Path, archive: bool | None
) -> None:
    """Without a guardrail the summarizer still reads the provider's refusal (A2)."""
    from app.guardrails.history import REFUSED_INPUT_TEXT, REFUSED_INPUTS

    backend = ScopedOffloadBackend(tmp_path, OffloadIdentity("owner", "thread", "run"), uuid4())
    model = _Recording(messages=itertools.cycle(["비교한 결과"]))
    model.sent = []
    agent = _agent(backend, InMemorySaver(), stored=True, archive=archive, model=model)
    config: Any = {"configurable": {"thread_id": "thread"}}
    await agent.ainvoke(_input(1), config)
    notice = AIMessage(content="거부 안내", response_metadata={REFUSED_INPUTS: ["turn-1"]})
    await agent.aupdate_state(config, {"messages": [notice]})
    model.sent.clear()

    await agent.ainvoke(_input(2), config)
    await agent.ainvoke(_input(3), config)

    state = (await agent.aget_state(config)).values
    assert state.get("_summarization_event")
    summaries = [text for text in model.sent if "원문-2" in text and "원문-3" not in text]
    assert summaries, "the summary call ran"
    assert all("원문-1" not in text for text in model.sent)
    assert any(REFUSED_INPUT_TEXT in text for text in summaries)


@pytest.mark.parametrize("stored", [False, True])
async def test_studio_summary_keeps_the_current_user_brief_on_resume_only(tmp_path, stored):
    from langchain_core.messages import ToolMessage

    backend = ScopedOffloadBackend(tmp_path, OffloadIdentity("owner", "thread", "run"), uuid4())
    model = _Recording(messages=itertools.cycle(["자동 요약과 제안"]))
    model.sent = []
    agent = _agent(backend, InMemorySaver(), stored=stored, archive=True, model=model)
    config: Any = {"configurable": {"thread_id": "thread"}}
    req = "예약은 74, 99, 83, 66명이야. 표는 한 시트에 담아 줘."
    messages: list[Any] = [HumanMessage(id="brief", content=req)]
    for i in range(12):
        token = f"step_{i}"
        messages.extend(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": token,
                            "name": "compose_studio_draft",
                            "args": {"code": "word " * 960},
                        }
                    ],
                ),
                ToolMessage(
                    "초안 작성 " + ("part " * 560), name="compose_studio_draft", tool_call_id=token
                ),
            ]
        )
    await agent.ainvoke({"messages": messages}, config)
    values = (await agent.aget_state(config)).values
    summary = values["_summarization_event"]["summary_message"]
    assert req not in summary.content
    assert req in model.sent[-1]
    assert sum(req in str(m.content) for m in values["messages"]) == 1
    await agent.ainvoke({"messages": [HumanMessage("별 사진을 만들어 줘")]}, config)
    assert req not in model.sent[-1]
