"""Production v3 messages may repeat completed blocks or split one PII span across blocks."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from typing import Literal
from uuid import uuid4

import pytest
from langchain_core.language_models._compat_bridge import message_to_events
from langchain_core.messages import AIMessage

from app.agent_runtime.protocol_events import StoredProtocolEvent, stored_protocol_event
from app.conversation_gate import native_stream
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.native_stream import NativeMessageGate
from app.conversation_gate.policy import GatePolicy
from app.schemas.conversation_gate import GateMode
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES

_RUN = str(uuid4())
_THREAD = str(uuid4())


def _record(data: Mapping[str, object], seq: int = 0) -> StoredProtocolEvent:
    return stored_protocol_event(
        method="messages", seq=seq, run_id=_RUN, thread_id=_THREAD, data=dict(data)
    )


def _gate() -> NativeMessageGate:
    return NativeMessageGate(GatePolicy(tenant_id=uuid4(), mode="enforce"))


def _delta(text: str, index: int = 0) -> StoredProtocolEvent:
    return _record(
        {
            "event": "content-block-delta",
            "index": index,
            "delta": {"type": "text-delta", "text": text},
        }
    )


def _completed(text: str, index: int = 0) -> StoredProtocolEvent:
    return _record(
        {"event": "content-block-finish", "index": index, "content": {"type": "text", "text": text}}
    )


async def _start(gate: NativeMessageGate) -> None:
    [start] = await gate.project(_record({"event": "message-start", "role": "ai", "id": "answer"}))
    assert start["data"] == {"event": "message-start", "id": "answer", "role": "ai"}


async def test_v3_bridge_multiblock_message_and_usage() -> None:
    gate = _gate()
    upstream = AIMessage(
        id="model-answer",
        content=[
            {"type": "text", "text": "Contact reader@"},
            {"type": "text", "text": "example.test to confirm."},
        ],
        usage_metadata={"input_tokens": 12, "output_tokens": 5, "total_tokens": 17},
        response_metadata={"provider_debug_blob": "sample-private@example.test"},
    )
    records = [
        item
        for seq, data in enumerate(message_to_events(upstream))
        for item in await gate.project(_record(data, seq))
    ]
    gate.finish()
    content = "".join(
        item["data"]["delta"]["text"]
        for item in records
        if item["data"]["event"] == "content-block-delta"
    )
    assert content == "Contact [이메일] to confirm."
    assert records[-1]["data"]["usage_metadata"]["total_tokens"] == 17
    assert records[-1]["id"] != records[-2]["id"]
    assert {item["data"]["id"] for item in records} == {"model-answer"}
    wire = json.dumps(records)
    assert "reader@" not in wire and "example.test" not in wire and "provider_debug" not in wire


async def test_web_approval_journal_keeps_only_completed_masked_arguments() -> None:
    gate = NativeMessageGate(GatePolicy(uuid4(), "enforce", surface="web_chat"))
    message = AIMessage(
        id="report",
        content="",
        tool_calls=[{"name": "report", "id": "call1", "args": {"text": "a@example.org"}}],
    )
    events = [
        item["data"]
        for seq, data in enumerate(message_to_events(message))
        for item in await gate.project(_record(data, seq))
    ]
    gate.finish()
    assert "a@example.org" not in repr(events)
    assert "args" not in events[1]["content"]
    assert events[2]["content"]["args"] == {"text": "[이메일]"}


async def test_long_checked_prefix_arrives_before_message_finishes() -> None:
    gate = _gate()
    await _start(gate)
    text = "The weather is pleasant today. " * 18
    partial = await gate.project(_delta(text + "owner@"))
    assert partial and partial[0]["data"]["delta"]["text"] in text
    assert "owner" not in str(partial)
    assert not await gate.project(_delta("example.test"))
    tail = await gate.project(_record({"event": "message-finish"}))
    assert (
        partial[0]["data"]["delta"]["text"] + tail[0]["data"]["delta"]["text"] == text + "[이메일]"
    )
    gate.finish()


@pytest.mark.parametrize("mode", ["observe", "enforce"])
async def test_formatted_answer_streams_in_order_through_the_native_gate(mode: GateMode) -> None:
    gate = NativeMessageGate(GatePolicy(tenant_id=uuid4(), mode=mode))
    await _start(gate)
    heading = "## 요약:\n"
    paragraph = "✅ I/O 및 build_version을 확인합니다. " * 8
    deltas = []
    for part in [heading, paragraph, paragraph, paragraph]:
        for event in await gate.project(_delta(part)):
            assert event["data"]["id"] == "answer"
            deltas.append(event["data"]["delta"]["text"])
    assert len(deltas) >= 2
    assert "".join(deltas).startswith(heading)
    tail, finish = await gate.project(_record({"event": "message-finish"}))
    assert finish["data"] == {"event": "message-finish", "id": "answer"}
    assert "".join([*deltas, tail["data"]["delta"]["text"]]) == heading + paragraph * 3
    gate.finish()


async def test_full_block_snapshot_replaces_withheld_text_without_losing_the_tail() -> None:
    gate = _gate()
    await _start(gate)
    assert await gate.project(_delta("hello ")) == []
    assert await gate.project(_completed("Hello reader@example.test.")) == []
    records = await gate.project(_record({"event": "message-finish"}))
    assert records[0]["data"]["delta"]["text"].startswith("Hello [이메일]")


async def test_incompatible_authoritative_snapshot_fails_explicitly() -> None:
    gate = _gate()
    await _start(gate)
    assert await gate.project(_delta("The weather is pleasant today. " * 18))
    assert not await gate.project(_completed("incompatible snapshot"))
    with pytest.raises(GateRejected) as failed:
        await gate.project(_record({"event": "message-finish"}))
    assert failed.value.reason == GateReason.POLICY_BLOCKED


async def test_interrupted_message_cannot_reopen_a_previously_published_prefix() -> None:
    gate = _gate()
    await _start(gate)
    assert await gate.project(_delta("The weather is pleasant today. " * 18))
    gate.discard()
    with pytest.raises(GateRejected):
        await _start(gate)


async def test_unfinished_and_unknown_blocks_never_release_unknown_payload() -> None:
    gate = _gate()
    await _start(gate)
    assert await gate.project(_delta("reader@")) == []
    with pytest.raises(GateRejected) as failed:
        await gate.project(
            _record(
                {
                    "event": "content-block-delta",
                    "index": 1,
                    "delta": {"type": "tool-call-delta", "args": "private-marker"},
                }
            )
        )
    assert failed.value.reason == GateReason.UNSUPPORTED_FIELD
    assert "private-marker" not in str(failed.value)
    with pytest.raises(GateRejected):
        gate.finish()


async def test_pending_output_deadline_and_total_encoded_body_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _gate()
    await _start(gate)
    monkeypatch.setattr(native_stream, "_PENDING_SECONDS", 0.002)
    assert not await gate.project(_delta("reader@"))
    await asyncio.sleep(0.012)
    with pytest.raises(GateRejected) as timed_out:
        await gate.project(_record({"event": "message-finish"}))
    assert timed_out.value.reason == GateReason.TIMEOUT
    assert gate.buffered_bytes == 0
    gate = _gate()
    await _start(gate)
    with pytest.raises(GateRejected) as limit:
        await gate.project(_delta("가" * (MAX_QUEUE_INPUT_BYTES // 3 + 1)))
    assert limit.value.reason == GateReason.LIMIT_EXCEEDED


async def test_non_streaming_complete_blocks_and_cancel_without_message_finish() -> None:
    gate = _gate()
    [row] = await gate.project(
        _record(
            {
                "type": "ai",
                "id": "complete",
                "content": [
                    {"type": "text", "text": "reader@"},
                    {"type": "text", "text": "example.test"},
                ],
                "additional_kwargs": {"provider_payload": "marker"},
            }
        )
    )
    assert row["data"] == {"id": "complete", "type": "ai", "content": "[이메일]"}
    await _start(gate)
    assert not await gate.project(_delta("partial"))
    with pytest.raises(GateRejected):
        gate.finish()
    gate.discard()
    assert gate.buffered_bytes == 0


async def test_parallel_messages_use_an_explicit_id_or_fail_closed() -> None:
    gate = _gate()
    for identity in ("first", "second"):
        await gate.project(_record({"event": "message-start", "id": identity, "role": "ai"}))
    for identity, text in (("first", "reader@"), ("second", "safe"), ("first", "example.test")):
        event = _delta(text)
        event["data"]["id"] = identity
        assert not await gate.project(event)
    assert gate.pending
    for identity, expected in (("second", "safe"), ("first", "[이메일]")):
        tail = await gate.project(_record({"event": "message-finish", "id": identity}))
        assert tail[0]["data"]["delta"]["text"] == expected
    assert not gate.pending
    gate.finish()

    with pytest.raises(GateRejected):
        await gate.project(_record({"event": "message-start", "id": "first", "role": "ai"}))
    gate = _gate()
    for identity in ("first", "second"):
        await gate.project(_record({"event": "message-start", "id": identity, "role": "ai"}))
    with pytest.raises(GateRejected) as ambiguous:
        await gate.project(_delta("cannot attribute"))
    assert ambiguous.value.reason == GateReason.UNSUPPORTED_FIELD
    assert gate.buffered_bytes == 0


async def test_observed_v3_tool_lifecycle_preserves_call_identity_and_hides_arguments() -> None:
    gate = NativeMessageGate(GatePolicy(tenant_id=uuid4(), mode="observe"))
    msg = AIMessage(
        id="assistant-tool-turn",
        content=[{"type": "text", "text": "Checking."}],
        tool_calls=[{"id": "call-weather", "name": "weather", "args": {"query": "private-marker"}}],
    )
    rows = [
        row["data"]
        for seq, incoming in enumerate(message_to_events(msg))
        for row in await gate.project(_record(incoming, seq))
    ]
    gate.finish()
    assert [row["content"] for row in rows if "content" in row] == [
        {"type": "tool_call", "id": "call-weather", "name": "weather"},
        {"type": "tool_call", "id": "call-weather", "name": "weather"},
    ]
    assert all(row["id"] == msg.id for row in rows)
    assert "private-marker" not in json.dumps(rows)
    assert "Checking." in json.dumps(rows)


@pytest.mark.parametrize(
    ("block", "allowed"),
    [
        ({"id": "call1", "name": "report"}, True),
        ({"id": "call1", "name": "delete_file"}, False),
        ({"id": "call2", "name": "report"}, False),
        ({"name": "report"}, False),
    ],
    ids=["same call", "another name", "another id", "no id"],
)
async def test_a_whole_answer_shows_only_a_call_that_was_checked(
    block: dict[str, str], allowed: bool
) -> None:
    """Anthropic repeats each call as a ``tool_use`` block in the content."""
    gate = NativeMessageGate(GatePolicy(uuid4(), "enforce", surface="web_chat"))
    answer = {
        "type": "ai",
        "id": "answer",
        "content": [{"type": "tool_use", "input": {}, **block}],
        "tool_calls": [{"name": "report", "id": "call1", "args": {}, "type": "tool_call"}],
    }
    if allowed:
        [event] = await gate.project(_record(answer))
        assert [call["name"] for call in event["data"]["tool_calls"]] == ["report"]
        assert event["data"]["content"] == ""
        return
    with pytest.raises(GateRejected) as error:
        await gate.project(_record(answer))
    assert error.value.reason is GateReason.UNSUPPORTED_FIELD


@pytest.mark.parametrize("reason", ["length", "tool_calls"])
@pytest.mark.parametrize("surface", ["room_text", "web_chat"])
async def test_a_room_keeps_nothing_of_an_answer_with_a_cut_call(
    surface: Literal["room_text", "web_chat"], reason: str
) -> None:
    """The answer is asked for again, and a Room result is read from what is kept here."""
    policy = GatePolicy(uuid4(), "off", surface=surface)
    gate = NativeMessageGate(policy, room_tools=frozenset({"ask_user"}))
    call = {"name": "ask_user", "id": "call1", "args": {"question": "Which"}, "type": "tool_call"}
    answer = {
        "type": "ai",
        "id": "answer",
        "content": "Let me ask.",
        "tool_calls": [call],
        "response_metadata": {"finish_reason": reason},
    }
    [event] = await gate.project(_record(answer))
    dropped = surface == "room_text" and reason == "length"
    assert event["data"]["content"] == ("" if dropped else "Let me ask.")
    assert ("tool_calls" in event["data"]) is not dropped


async def test_text_after_an_open_thinking_block_is_sent_at_once() -> None:
    """LangChain closes every block of a message together, at its end."""
    gate = _gate()
    await _start(gate)
    thinking = {"event": "content-block-start", "index": 0, "content": {"type": "reasoning"}}
    assert await gate.project(_record(thinking)) == []
    text = "The weather is pleasant today. " * 18
    [sent] = await gate.project(_delta(text, index=1))
    assert sent["data"]["index"] == 0
    assert text.startswith(sent["data"]["delta"]["text"]) and sent["data"]["delta"]["text"]
