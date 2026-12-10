from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessageChunk

from app.agent_runtime.ag_ui_v1 import AgUiV1Projector
from app.agent_runtime.langgraph_protocol_adapter import adapt_stream_mode_chunk
from app.agent_runtime.protocol_events import StoredProtocolEvent, stored_protocol_event
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.legacy_message import LegacyMessageChunks
from app.conversation_gate.native_delivery import NativeOutputGate
from app.conversation_gate.native_stream import NativeMessageGate
from app.conversation_gate.policy import CompanyMinimum, GatePolicy

POLICY = GatePolicy(uuid4(), "enforce")
NAMESPACE = ("child",)


def chunk(seq: int, content: str, **fields: Any) -> StoredProtocolEvent:
    message = AIMessageChunk(id="reply", content=content, **fields)
    return adapt_stream_mode_chunk(
        (NAMESPACE, "messages", (message, {"trace_payload": "untrusted"})),
        run_id="run",
        thread_id="thread",
        seq=seq,
        event_id=f"upstream-{seq}",
    )


def complete() -> StoredProtocolEvent:
    return stored_protocol_event(
        run_id="run", thread_id="thread", seq=12, method="lifecycle", data={"event": "completed"}
    )


async def test_real_stream_mode_chunks_finish_on_run_terminal_without_leaking_split_email() -> None:
    legacy, messages = LegacyMessageChunks(POLICY), NativeMessageGate(POLICY)
    for event in (
        chunk(1, "The answer is: fallback."),
        chunk(2, "sample@"),
        chunk(3, "example.invalid"),
        chunk(
            4,
            "",
            chunk_position="last",
            usage_metadata={"input_tokens": 3, "output_tokens": 4, "total_tokens": 7},
        ),
    ):
        assert "chunk_position" not in event["data"]
        for new in await legacy.feed(event, "reply"):
            for sent in await messages.project(new):
                assert "fallback" not in str(sent) and "untrusted" not in str(sent)
    normalized = legacy.finish(complete())
    assert len(normalized) == 1 and normalized[0]["namespace"] == list(NAMESPACE)
    checked = await messages.project(normalized[0])
    messages.finish()
    assert [event["data"]["event"] for event in checked] == [
        "content-block-delta",
        "message-finish",
    ]
    assert checked[0]["data"]["delta"]["text"].startswith("The answer is: ")
    assert "fallback" not in str(checked) and "example.invalid" not in str(checked)
    assert checked[-1]["data"]["usage_metadata"] == {
        "input_tokens": 3,
        "output_tokens": 4,
        "total_tokens": 7,
    }
    assert len({event["id"] for event in checked}) == len(checked)
    assert legacy.finish(complete()) == []


async def test_interleaved_ids_keep_their_usage_and_original_namespace_at_terminal() -> None:
    legacy = LegacyMessageChunks(POLICY)
    for seq, identity, count in ((1, "alpha", 5), (2, "beta", 8), (3, "alpha", 0)):
        event = chunk(
            seq,
            "text",
            usage_metadata={"input_tokens": 2, "output_tokens": count, "total_tokens": 2 + count},
        )
        event["data"]["id"] = identity
        frames = await legacy.feed(event, identity)
        assert len({frame["id"] for frame in frames}) == len(frames)
        assert frames[-1]["id"] == event["id"]
    alpha, beta = [*legacy.finish(complete(), {"alpha"}), *legacy.finish(complete())]
    assert alpha["id"] != beta["id"]
    assert alpha["namespace"] == beta["namespace"] == list(NAMESPACE)
    assert [frame["data"]["usage_metadata"]["output_tokens"] for frame in (alpha, beta)] == [5, 8]


@pytest.mark.parametrize(
    "untrusted",
    [
        {"tool_call_chunks": [{"args": "private"}]},
        {"content": [{"type": "thinking", "text": "private"}]},
        {"id": None},
    ],
)
async def test_unsupported_chunks_never_enter_message_state(untrusted: dict[str, Any]) -> None:
    legacy = LegacyMessageChunks(POLICY)
    event = chunk(1, "private")
    event["data"].update(untrusted)
    with pytest.raises(GateRejected) as denied:
        await legacy.feed(event, "reply")
    assert denied.value.reason is GateReason.UNSUPPORTED_FIELD
    assert "private" not in str(denied.value)
    assert not legacy.finish(complete())


async def test_root_terminal_flushes_checked_fallback_messages_before_completion() -> None:
    gate = NativeOutputGate(POLICY, run_id="run", thread_id="thread")
    before: list[StoredProtocolEvent] = []
    for seq, scope, text in (
        (1, [], "Root answer: private."),
        (2, ["child"], "Child answer: other."),
        (3, [], "fallback@example.invalid"),
        (4, ["child"], "mail@example.invalid"),
    ):
        event = chunk(
            seq,
            text,
            usage_metadata={"input_tokens": 2, "output_tokens": seq, "total_tokens": seq + 2},
        )
        event["namespace"] = scope
        before.extend(await gate.project(event))
    assert [item["data"]["event"] for item in before] == ["message-start", "message-start"]
    terminal = await gate.project(complete())
    assert terminal[-1]["method"] == "lifecycle" and terminal[-1]["data"]["event"] == "completed"
    cursors = [item["id"] for item in [*before, *terminal]]
    assert len(set(cursors)) == len(cursors)
    for scope, prefix, count in (([], "Root answer: ", 3), (["child"], "Child answer: ", 4)):
        chunks = [
            item["data"]
            for item in terminal
            if item["namespace"] == scope and item["method"] == "messages"
        ]
        assert [item["event"] for item in chunks] == ["content-block-delta", "message-finish"]
        assert chunks[0]["delta"]["text"].startswith(prefix)
        assert chunks[1]["usage_metadata"]["output_tokens"] == count
    for marker in ("private.", "other.", "fallback@", "mail@", "example.invalid"):
        assert marker not in str([*before, *terminal])


@pytest.mark.parametrize("status", ["failed", "canceled", "interrupted"])
async def test_unsuccessful_terminal_discards_pending_fallback_text(status: str) -> None:
    gate = NativeOutputGate(POLICY, run_id="run", thread_id="thread")
    start = await gate.project(chunk(1, "short uninspected text"))
    ending = complete()
    ending["data"] = {"event": status}
    terminal = await gate.project(ending)
    assert [item["method"] for item in terminal] == ["lifecycle"]
    assert "short uninspected text" not in str([*start, *terminal])


async def test_observed_real_tool_chunks_expose_identity_without_argument_fragments() -> None:
    gate = NativeOutputGate(replace(POLICY, mode="observe"), run_id="run", thread_id="thread")
    frames = []
    for seq, fragment in enumerate(
        (
            {"id": "call_query", "name": "lookup", "index": 0, "args": '{"query":'},
            {"id": None, "name": None, "index": 0, "args": '"private-probe"}'},
            # LangChain also creates a nameless convenience tool_call for "{}".
            {"id": None, "name": None, "index": 0, "args": "{}"},
        ),
        1,
    ):
        event = chunk(seq, "", tool_call_chunks=[fragment])
        event["namespace"] = []
        assert event["data"]["tool_call_chunks"][0]["args"] == fragment["args"]
        frames.extend(await gate.project(event))
        assert event["data"]["tool_call_chunks"][0]["args"] == fragment["args"]
    assert frames[-1]["data"]["content"] == {
        "type": "tool_call",
        "id": "call_query",
        "name": "lookup",
    }
    for seq, phase in ((4, "tool-started"), (5, "tool-finished")):
        event = stored_protocol_event(
            run_id="run",
            thread_id="thread",
            seq=seq,
            method="tools",
            data={
                "event": phase,
                "tool_call_id": "call_query",
                "name": "lookup",
                "args": {"query": "private-probe"},
                "content": "private-probe",
            },
        )
        frames.extend(await gate.project(event))
    frames.extend(await gate.project(complete()))
    blocks = [
        item["data"]["content"]
        for item in frames
        if item["data"].get("event") == "content-block-finish"
    ]
    assert blocks == [{"type": "tool_call", "id": "call_query", "name": "lookup"}]
    assert frames[-1]["data"]["event"] == "completed"
    assert "private-probe" not in str(frames)
    projector = AgUiV1Projector(thread_id="thread", run_id="run")
    public = [
        item.model_dump(mode="json", by_alias=True)
        for frame in frames
        for item in projector.project(frame)
    ]
    [started] = [item for item in public if item["type"] == "TOOL_CALL_START"]
    [result] = [item for item in public if item["type"] == "TOOL_CALL_RESULT"]
    assert started["parentMessageId"] and started["toolCallId"] == result["toolCallId"]
    assert "private-probe" not in str(public)


@pytest.mark.parametrize(
    ("policy", "kind"),
    [
        (POLICY, "tool_call_chunk"),
        (
            replace(
                POLICY,
                mode="observe",
                minimums=(CompanyMinimum("egress", ("common",), None, "redact"),),
            ),
            "tool_call_chunk",
        ),
        (replace(POLICY, mode="observe"), "arbitrary_tool_result"),
    ],
)
async def test_unknown_or_mandatory_fallback_tool_data_stays_closed(
    policy: GatePolicy, kind: str
) -> None:
    gate = NativeOutputGate(policy, run_id="run", thread_id="thread")
    event = chunk(
        1,
        "",
        tool_call_chunks=[
            {"id": "call_one", "name": "lookup", "args": "private-probe", "index": 0}
        ],
    )
    event["data"]["tool_call_chunks"][0]["type"] = kind
    with pytest.raises(GateRejected) as rejected:
        await gate.project(event)
    assert rejected.value.reason is GateReason.UNSUPPORTED_FIELD
    assert "private-probe" not in str(rejected.value)
