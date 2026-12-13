from __future__ import annotations

import json
from contextlib import ExitStack
from typing import Any
from unittest.mock import patch

import pytest

from app.agent_runtime.langgraph_streaming import stream_agent_response_langgraph
from app.agent_runtime.recovery_stream import RecoveryStreamCursor, continue_protocol_delivery
from tests.agent_runtime.langgraph_streaming_fixtures import (
    FakeArtifactRecorder,
    ProtocolAgent,
    sse_payload,
)


def test_boundaries_and_replays_do_not_reuse_a_tool_name() -> None:
    from app.agent_runtime.protocol_events import stored_protocol_event
    from app.agent_runtime.protocol_side_effects import ToolResultIndex

    index = ToolResultIndex()

    def event(phase: str, run: str = "r1", ns: str = "lane", name: str | None = None):
        return stored_protocol_event(
            run_id=run,
            thread_id="thread",
            seq=1,
            method="tools",
            namespace=[ns],
            data={"event": phase, "tool_call_id": "a", "name": name},
        )

    start = event("tool-started", name="execute_in_skill")
    end = event("tool-finished")
    assert index.resolve(start) is None
    assert index.resolve(event("tool-finished", run="other")) is None
    assert index.resolve(event("tool-finished", ns="other")) is None
    assert index.resolve(end)
    assert index.resolve(end) is None
    assert "tool_name" not in end["data"]
    reverse = ToolResultIndex()
    assert not reverse.resolve(end)
    recovered = reverse.resolve(start)
    assert recovered and recovered["data"] == {**end["data"], "tool_name": "execute_in_skill"}
    assert not reverse.resolve(end)
    assert not reverse.resolve(start)
    mismatch = ToolResultIndex()
    mismatch.resolve(start)
    assert not mismatch.resolve(event("tool-finished", name="different"))


@pytest.mark.asyncio
async def test_failed_registration_emits_only_a_neutral_signal() -> None:
    from app.agent_runtime.protocol_events import stored_protocol_event
    from app.agent_runtime.protocol_side_effects import collect_protocol_side_effect_events

    class BrokenRecorder(FakeArtifactRecorder):
        async def collect_after_tool_result(
            self, *, tool_name: str, tool_call_id: str | None
        ) -> list[dict[str, object]]:
            raise RuntimeError("private-marker")

    event = stored_protocol_event(
        run_id="r",
        thread_id="t",
        seq=8,
        method="tools",
        data={"event": "tool-finished", "tool_call_id": "a", "name": "execute_in_skill"},
    )
    rows, seq = await collect_protocol_side_effect_events(
        event, artifact_recorder=BrokenRecorder(), next_seq=9
    )
    assert seq == 10 and len(rows) == 1
    assert rows[0]["data"] == {"name": "file_registration_failed", "payload": {"run_id": "r"}}
    assert "private-marker" not in str(rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("reverse", [False, True])
async def test_artifacts_use_the_exact_start_when_the_finish_omits_its_name(reverse: bool) -> None:
    def event(seq: int, data: dict[str, str]) -> dict[str, Any]:
        return {
            "type": "event",
            "method": "tools",
            "params": {"namespace": [], "data": data},
            "seq": seq,
            "event_id": str(seq),
        }

    start = {"event": "tool-started", "tool_name": "execute_in_skill", "tool_call_id": "a"}
    finish = {"event": "tool-finished", "tool_call_id": "a", "output": "done"}
    recorder = FakeArtifactRecorder()
    events = [
        event(1, finish if reverse else start),
        event(2, {**finish, "tool_call_id": "other"}),
        event(3, start if reverse else finish),
        event(4, finish),
    ]
    chunks = [
        chunk
        async for chunk in stream_agent_response_langgraph(
            ProtocolAgent(events),
            {"messages": []},
            {"configurable": {"thread_id": "thread-artifacts"}},
            artifact_recorder=recorder,
            run_id="run-artifacts",
        )
    ]
    assert recorder.calls == [("execute_in_skill", "a")]
    assert sum("file_event" in chunk for chunk in chunks) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["normal", "fenced", "resumed", "already_finished"])
async def test_late_text_completes_a_result_without_registering_the_file_twice(mode: str) -> None:
    def event(seq: int, **data: Any) -> dict[str, Any]:
        return {
            "type": "event",
            "method": "tools",
            "params": {"namespace": [], "data": {"tool_call_id": "a", **data}},
            "seq": seq,
            "event_id": str(seq),
        }

    recorder = FakeArtifactRecorder()
    events = [
        event(1, event="tool-started", name="execute_in_skill"),
        event(2, event="tool-finished", output={"content": "internal"}),
        event(3, event="tool-finished", name="other", content="wrong tool"),
        event(4, event="tool-finished", name="execute_in_skill", content="document created"),
        event(5, event="tool-finished", name="execute_in_skill", content="replayed"),
    ]
    with ExitStack() as stack:
        if mode == "fenced":
            stack.enter_context(patch("app.agent_runtime.langgraph_streaming.current_run_fence"))
        elif mode in {"resumed", "already_finished"}:
            phases = (
                frozenset({("start", "a"), ("finish", "a")})
                if mode == "already_finished"
                else frozenset()
            )
            cursor = RecoveryStreamCursor(
                "run-artifacts",
                "thread-artifacts",
                1,
                frozenset(),
                phases,
                frozenset(),
                None,
                frozenset(),
            )
            stack.enter_context(continue_protocol_delivery(cursor))
        chunks = [
            chunk
            async for chunk in stream_agent_response_langgraph(
                ProtocolAgent(events),
                {"messages": []},
                {"configurable": {"thread_id": "thread-artifacts"}},
                artifact_recorder=recorder,
                run_id="run-artifacts",
            )
        ]
    if mode == "already_finished":
        assert not recorder.calls
        assert not any("ui_data" in chunk or "file_event" in chunk for chunk in chunks)
        return
    if mode != "normal":
        assert sum(sse_payload(chunk)["method"] == "tools" for chunk in chunks) == 2
    assert recorder.calls == [("execute_in_skill", "a")]
    assert sum("file_event" in chunk for chunk in chunks) == 1
    rows = [sse_payload(chunk)["params"]["data"] for chunk in chunks if "ui_data" in chunk]
    assert [row["payload"]["props"] for row in rows] == [{"lines": "document created"}]


@pytest.mark.asyncio
async def test_langgraph_streaming_emits_file_event_after_artifact_tool_result() -> None:
    raw_event = {
        "type": "event",
        "method": "tools",
        "params": {
            "namespace": [],
            "data": {
                "event": "tool-finished",
                "tool_name": "execute_in_skill",
                "tool_call_id": "call-1",
                "output": "done",
            },
        },
        "seq": 1,
        "event_id": "tool-finished-1",
    }
    recorder = FakeArtifactRecorder()
    agent = ProtocolAgent([raw_event])

    chunks = [
        chunk
        async for chunk in stream_agent_response_langgraph(
            agent,
            {"messages": []},
            {"configurable": {"thread_id": "thread-artifacts"}},
            artifact_recorder=recorder,
            run_id="run-artifacts",
        )
    ]

    payloads = [sse_payload(chunk) for chunk in chunks]
    assert recorder.prepared is True
    assert recorder.calls == [("execute_in_skill", "call-1")]
    assert [payload["method"] for payload in payloads] == [
        "lifecycle",
        "tools",
        "custom",
        "custom",
        "lifecycle",
    ]
    assert payloads[2]["params"]["data"] == {
        "name": "file_event",
        "payload": {
            "op": "created",
            "id": "artifact-1",
            "path": "report.md",
        },
    }
    ui_data = payloads[3]["params"]["data"]
    assert ui_data["name"] == "ui_data"
    assert ui_data["payload"]["type"] == "terminal"
    assert ui_data["payload"]["props"] == {"lines": "done"}
    assert ui_data["payload"]["tool_call_id"] == "call-1"


@pytest.mark.asyncio
async def test_langgraph_streaming_emits_ui_data_event_after_demo_tool_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.config import settings

    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", True)
    raw_event: dict[str, Any] = {
        "type": "event",
        "method": "tools",
        "params": {
            "namespace": [],
            "data": {
                "event": "tool-finished",
                "tool_name": "e2e_ui_data_demo",
                "tool_call_id": "ui-data-call-1",
                "output": json.dumps({"ui_type": "demo_note", "text": "demo note"}),
            },
        },
        "seq": 1,
        "event_id": "ui-data-tool-finished-1",
    }
    agent = ProtocolAgent([raw_event])

    chunks = [
        chunk
        async for chunk in stream_agent_response_langgraph(
            agent,
            {"messages": []},
            {"configurable": {"thread_id": "thread-ui-data"}},
            run_id="run-ui-data",
        )
    ]

    payloads = [sse_payload(chunk) for chunk in chunks]
    assert [payload["method"] for payload in payloads] == [
        "lifecycle",
        "tools",
        "custom",
        "lifecycle",
    ]
    assert payloads[2]["params"]["data"] == {
        "name": "ui_data",
        "payload": {
            "schema_version": 1,
            "type": "demo_note",
            "message_id": None,
            "run_id": "run-ui-data",
            "tool_call_id": "ui-data-call-1",
            "props": {"text": "demo note"},
        },
    }


@pytest.mark.asyncio
async def test_langgraph_streaming_emits_memory_event_after_memory_tool_result() -> None:
    raw_event: dict[str, Any] = {
        "type": "event",
        "method": "tools",
        "params": {
            "namespace": [],
            "data": {
                "event": "tool-finished",
                "tool_name": "save_user_memory",
                "tool_call_id": "memory-call-1",
                "output": json.dumps(
                    {
                        "memory_event": "memory_saved",
                        "id": "memory-1",
                        "scope": "user",
                        "content": "User prefers concise answers.",
                        "reason": None,
                        "policy": "auto",
                    }
                ),
            },
        },
        "seq": 1,
        "event_id": "memory-tool-finished-1",
    }
    agent = ProtocolAgent([raw_event])

    chunks = [
        chunk
        async for chunk in stream_agent_response_langgraph(
            agent,
            {"messages": []},
            {"configurable": {"thread_id": "thread-memory"}},
            run_id="run-memory",
        )
    ]

    payloads = [sse_payload(chunk) for chunk in chunks]
    assert [payload["method"] for payload in payloads] == [
        "lifecycle",
        "tools",
        "custom",
        "lifecycle",
    ]
    assert payloads[2]["params"]["data"] == {
        "name": "memory_saved",
        "payload": {
            "id": "memory-1",
            "tool_call_id": "memory-call-1",
            "scope": "user",
            "content": "User prefers concise answers.",
            "reason": None,
            "policy": "auto",
        },
    }
