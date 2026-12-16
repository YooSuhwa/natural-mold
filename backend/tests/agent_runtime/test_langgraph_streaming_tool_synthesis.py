from __future__ import annotations

from typing import Any

import pytest

from app.agent_runtime.langgraph_streaming import stream_agent_response_langgraph


class ProtocolAgent:
    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.events = events

    async def astream_events(self, *_args: Any, **_kwargs: Any) -> Any:
        async def _stream() -> Any:
            for event in self.events:
                yield event

        return _stream()


class FakeArtifactRecorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    async def prepare(self) -> None:
        return None

    async def collect_after_tool_result(
        self,
        *,
        tool_name: str,
        tool_call_id: str | None,
    ) -> list[dict[str, object]]:
        self.calls.append((tool_name, tool_call_id))
        return [{"op": "created", "id": "artifact-1", "path": "report.md"}]


@pytest.mark.asyncio
async def test_values_tool_message_drives_artifact_side_effects() -> None:
    raw_event = {
        "type": "event",
        "method": "values",
        "params": {
            "namespace": [],
            "data": {
                "messages": [
                    {
                        "type": "ai",
                        "tool_calls": [
                            {
                                "id": "call-docx",
                                "name": "execute_in_skill",
                                "args": {"command": "node create_report.cjs"},
                            }
                        ],
                    },
                    {
                        "type": "tool",
                        "name": "execute_in_skill",
                        "tool_call_id": "call-docx",
                        "content": "OUTPUT_FILES: report.md",
                        "status": "success",
                    },
                ]
            },
        },
        "seq": 1,
        "event_id": "values-1",
    }
    recorder = FakeArtifactRecorder()

    chunks = [
        chunk
        async for chunk in stream_agent_response_langgraph(
            ProtocolAgent([raw_event]),
            {"messages": []},
            {"configurable": {"thread_id": "thread-artifacts"}},
            artifact_recorder=recorder,
            run_id="run-artifacts",
        )
    ]

    assert recorder.calls == [("execute_in_skill", "call-docx")]
    assert any('"method":"custom"' in chunk and '"name":"file_event"' in chunk for chunk in chunks)


@pytest.mark.asyncio
async def test_protected_web_records_one_file_without_serializing_the_recorder_payload() -> None:
    from uuid import uuid4

    from app.conversation_gate.policy import GatePolicy

    run_id, thread_id, artifact, version = (str(uuid4()) for _ in range(4))
    stored: list[dict[str, Any]] = []

    class WebRecorder(FakeArtifactRecorder):
        async def collect_after_tool_result(
            self, *, tool_name: str, tool_call_id: str | None
        ) -> list[dict[str, object]]:
            self.calls.append((tool_name, tool_call_id))
            return [
                {
                    "id": artifact,
                    "version_id": version,
                    "op": "created",
                    "run_id": run_id,
                    "conversation_id": thread_id,
                    "path": "private-name.docx",
                    "title": "private title",
                }
            ]

    async def save(events: list[dict[str, Any]]) -> None:
        stored.extend(events)

    recorder = WebRecorder()
    messages = [
        {
            "type": "ai",
            "content": "",
            "tool_calls": [{"id": "call-docx", "name": "execute_in_skill", "args": {}}],
        },
        {
            "type": "tool",
            "name": "execute_in_skill",
            "tool_call_id": "call-docx",
            "content": "ok",
            "status": "success",
        },
    ]
    events = [
        {
            "type": "event",
            "method": "values",
            "params": {"namespace": [], "data": {"messages": messages}},
            "seq": n,
            "event_id": f"values-{n}",
        }
        for n in (1, 2)
    ]
    chunks = [
        chunk
        async for chunk in stream_agent_response_langgraph(
            ProtocolAgent(events),
            {"messages": []},
            {"configurable": {"thread_id": thread_id}},
            artifact_recorder=recorder,
            run_id=run_id,
            persist_callback=save,
            output_policy=GatePolicy(uuid4(), "enforce", surface="web_chat"),
        )
    ]
    assert recorder.calls == [("execute_in_skill", "call-docx")]
    assert "private-name" not in str((stored, chunks))
    assert "private title" not in str((stored, chunks))
    assert sum("file_event" in chunk for chunk in chunks) == 1
    [file] = [
        entry["data"]["payload"] for entry in stored if entry["data"].get("name") == "file_event"
    ]
    assert file == {
        "id": artifact,
        "version_id": version,
        "op": "created",
        "conversation_id": thread_id,
        "run_id": run_id,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["conversation_id", "run_id", "version_id", "id", "op"])
async def test_protected_file_delivery_rejects_wrong_scope_and_invalid_references(
    field: str,
) -> None:
    from uuid import uuid4

    from app.conversation_gate.decisions import GateRejected
    from app.conversation_gate.native_delivery import NativeOutputGate
    from app.conversation_gate.policy import GatePolicy

    run_id, thread_id = str(uuid4()), str(uuid4())
    gate = NativeOutputGate(
        GatePolicy(uuid4(), "enforce", surface="web_chat"), run_id=run_id, thread_id=thread_id
    )
    payload: dict[str, object] = {
        "conversation_id": thread_id,
        "run_id": run_id,
        "id": str(uuid4()),
        "version_id": str(uuid4()),
        "op": "created",
    }
    payload[field] = str(uuid4()) if field in ("conversation_id", "run_id") else "untrusted"
    with pytest.raises(GateRejected):
        await gate.registered_file(payload, 1)
