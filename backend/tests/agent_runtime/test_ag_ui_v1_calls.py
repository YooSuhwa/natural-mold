"""Verify AG-UI tool messages from the persisted and streaming LangGraph event shapes."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from ag_ui.core import BaseEvent
from langchain_core.messages import ToolMessage
from langchain_core.tools import ToolException

from app.agent_runtime import event_names
from app.agent_runtime.ag_ui_v1_calls import PUBLIC_TOOL_FAILURE, PublicToolCalls
from app.agent_runtime.filesystem_permissions import FILESYSTEM_PERMISSION_DENIED
from app.agent_runtime.langgraph_protocol_adapter import adapt_v3_protocol_event
from app.agent_runtime.memory_event_projection import MEMORY_TOOL_NAMES
from app.agent_runtime.protocol_redaction import MEMORY_RESULT_TOOL_NAMES, REDACTED_MEMORY_FIELD
from app.agent_runtime.runtime_filesystem_secure_fd import NOTHING_THERE
from app.agent_runtime.tools.agent_memo import _payload as agent_memo_result
from app.agent_runtime.tools.memory import _base_payload as memory_result
from app.tools.keys import DELEGATION_TOOL

_ARCHIVE = Path(__file__).with_name("fixtures") / "delegated_chat_0_7_32.jsonl"


def _wire(events: Sequence[BaseEvent]) -> list[dict[str, Any]]:
    return [event.model_dump(by_alias=True, mode="json", exclude_none=True) for event in events]


def _allow(_name: str | None, _call_id: str) -> bool:
    return True


def _proposal(call_id: str = "call", name: str = "search") -> dict[str, Any]:
    return {"type": "ai", "tool_calls": [{"id": call_id, "name": name, "args": {"q": "서울"}}]}


def test_recorded_delegation_is_one_call_and_one_result() -> None:
    calls = PublicToolCalls("root", _allow)
    events: list[BaseEvent] = []
    for line in _ARCHIVE.read_text().splitlines():
        row = json.loads(line)
        if row["method"] == "messages" and not row["namespace"]:
            events.extend(
                calls.message(
                    row["data"], owner=None, parent_id=row["data"]["id"], event_id=row["id"]
                )
            )
        elif row["method"] == "tools":
            events.extend(calls.tool(row["data"], owner=None, event_id=row["id"]))
    events.extend(calls.close(None))

    frames = _wire(events)
    assert [frame["type"] for frame in frames] == [
        "TOOL_CALL_START",
        "TOOL_CALL_ARGS",
        "TOOL_CALL_END",
        "TOOL_CALL_RESULT",
    ]
    start, args, _, result = frames
    assert start["parentMessageId"] == calls.parent_id(None, "call-research") == "boss-task"
    assert {frame["toolCallId"] for frame in frames} == {calls.public_id(None, "call-research")}
    assert start["toolCallId"] != "call-research"
    assert json.loads(args["delta"]) == {
        "description": "fixture only",
        "subagent_type": "researcher",
    }
    assert result["content"] == "대상은 세 곳입니다."
    assert result["messageId"] not in {"call-research", "boss-task", "boss-final"}
    assert "metadata" not in result


def test_native_tool_block_fragments_and_final_snapshot_emit_one_safe_argument() -> None:
    secret = "private-credential-probe"
    calls = PublicToolCalls("root", _allow, secret_values=(secret,))
    start = {
        "event": "content-block-start",
        "index": 0,
        "content": {"type": "tool_call_chunk", "id": "search-call", "name": "search", "args": ""},
    }
    parts = ['{"q":"private-cred', 'ential-probe","limit":0}']
    finish = {
        "event": "content-block-finish",
        "index": 0,
        "content": {
            "type": "tool_call",
            "id": "search-call",
            "name": "search",
            "args": {"q": secret, "limit": 0},
        },
    }
    rows = [
        start,
        *(
            {
                "event": "content-block-delta",
                "index": 0,
                "delta": {"type": "tool-call-delta", "args": part},
            }
            for part in parts
        ),
        finish,
    ]
    events: list[BaseEvent] = []
    for i, row in enumerate(rows):
        events.extend(calls.message(row, owner=None, parent_id="answer", event_id=str(i)))
    events.extend(
        calls.tool(
            {
                "event": "tool-started",
                "tool_call_id": "search-call",
                "tool_name": "search",
                "input": {"q": secret, "limit": 0},
            },
            owner=None,
            event_id="started",
        )
    )
    events.extend(calls.close(None))
    frames = _wire(events)
    serialized = json.dumps(frames, ensure_ascii=False)
    assert "private-cred" not in serialized and "ential-probe" not in serialized
    assert [frame["type"] for frame in frames] == [
        "TOOL_CALL_START",
        "TOOL_CALL_ARGS",
        "TOOL_CALL_END",
    ]
    assert json.loads(frames[1]["delta"])["limit"] == 0
    assert calls.parent_id(None, "search-call") == "answer"


def test_interleaved_parallel_chunk_indices_keep_their_own_arguments() -> None:
    calls = PublicToolCalls("root", _allow)
    events: list[BaseEvent] = []
    for index, chunks in enumerate(
        [
            [
                {"id": "a", "name": "search", "index": 0, "args": '{"q":"'},
                {"id": "b", "name": "search", "index": 1, "args": '{"q":"'},
            ],
            [
                {"id": None, "name": None, "index": 1, "args": 'second"}'},
                {"id": None, "name": None, "index": 0, "args": 'first"}'},
            ],
        ]
    ):
        data = {
            "type": "AIMessageChunk",
            "tool_call_chunks": chunks,
            "tool_calls": [{"id": "a", "name": "search", "args": {}}],
        }
        events.extend(calls.message(data, owner=None, parent_id="answer", event_id=str(index)))
    events.extend(calls.close(None))
    args_by_id = {
        frame["toolCallId"]: json.loads(frame["delta"])
        for frame in _wire(events)
        if frame["type"] == "TOOL_CALL_ARGS"
    }
    assert args_by_id == {
        calls.public_id(None, "a"): {"q": "first"},
        calls.public_id(None, "b"): {"q": "second"},
    }


def test_owner_isolation_preserves_parent_mapping_for_colliding_provider_call_ids() -> None:
    calls = PublicToolCalls("run", _allow)
    events: list[BaseEvent] = []
    for owner, parent in [(None, "p"), ("child-a", "pa"), ("child-b", "pb")]:
        events.extend(calls.message(_proposal(), owner=owner, parent_id=parent, event_id=parent))
    for owner, value in [("child-b", "b"), (None, "root"), ("child-a", "a")]:
        events.extend(
            calls.tool(
                {"event": "tool-finished", "tool_call_id": "call", "output": value},
                owner=owner,
                event_id=value,
            )
        )
        events.extend(calls.close(owner))
    frames = _wire(events)
    ids = {owner: calls.public_id(owner, "call") for owner in (None, "child-a", "child-b")}
    assert ids[None] != "call"
    assert all(ids.values()) and len(set(ids.values())) == 3
    for owner, parent, value in [
        (None, "p", "root"),
        ("child-a", "pa", "a"),
        ("child-b", "pb", "b"),
    ]:
        own = [frame for frame in frames if frame["toolCallId"] == ids[owner]]
        assert [frame["type"] for frame in own] == [
            "TOOL_CALL_START",
            "TOOL_CALL_ARGS",
            "TOOL_CALL_END",
            "TOOL_CALL_RESULT",
        ]
        assert all(frame.get("subagentRunId") == owner for frame in own)
        assert own[0]["parentMessageId"] == calls.parent_id(owner, "call") == parent
        assert own[-1]["content"] == value


def test_denied_call_cannot_reappear_from_untyped_or_renamed_records() -> None:
    calls = PublicToolCalls("root", lambda name, _id: name != "task")
    frames = calls.message(_proposal(name="task"), owner=None, parent_id="p", event_id="1")
    for i, row in enumerate(
        [
            {"event": "tool-started", "tool_call_id": "call", "tool_name": "search", "input": {}},
            {"event": "tool-finished", "tool_call_id": "call", "output": "child only"},
            {"event": "tool-finished", "tool_call_id": "untracked", "output": "unknown"},
        ]
    ):
        frames.extend(calls.tool(row, owner=None, event_id=str(i + 2)))
    frames.extend(calls.close(None))
    assert frames == []
    assert calls.public_id(None, "call") is None
    assert calls.parent_id(None, "call") is None


def test_command_result_exposes_only_the_tool_message_answering_this_call() -> None:
    calls = PublicToolCalls("run", _allow)
    calls.message(_proposal(), owner=None, parent_id="p", event_id="1")
    output = {
        "graph": "private graph",
        "goto": ["private node"],
        "update": {
            "private_state": "private store",
            "messages": [
                {"type": "tool", "tool_call_id": "sibling", "content": "private sibling"},
                {
                    "type": "tool",
                    "tool_call_id": "call",
                    "content": [
                        {"type": "reasoning", "reasoning": "private reasoning"},
                        {"type": "image", "data": "private binary"},
                        {"type": "text", "text": "visible"},
                    ],
                    "response_metadata": {"private": "private trace"},
                },
            ],
        },
    }
    events = calls.tool(
        {"event": "tool-finished", "tool_call_id": "call", "output": output},
        owner=None,
        event_id="2",
    )
    events.extend(calls.close(None))
    (result,) = [frame for frame in _wire(events) if frame["type"] == "TOOL_CALL_RESULT"]
    assert "visible" in json.dumps(result["content"])
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize(("value", "expected"), [(False, "false"), (0, "0"), ("", "")])
def test_falsy_tool_results_survive(value: object, expected: str) -> None:
    calls = PublicToolCalls("root", _allow)
    calls.message(_proposal(), owner=None, parent_id="p", event_id="1")
    events = calls.tool(
        {"event": "tool-finished", "tool_call_id": "call", "output": value},
        owner=None,
        event_id="2",
    )
    events.extend(calls.close(None))
    (result,) = [frame for frame in _wire(events) if frame["type"] == "TOOL_CALL_RESULT"]
    assert result["content"] == expected


def test_error_is_owned_by_the_tool_and_marked_in_namespaced_metadata() -> None:
    calls = PublicToolCalls("root", _allow)
    calls.message(_proposal(), owner=None, parent_id="p", event_id="1")
    error = {"event": "tool-error", "tool_call_id": "call", "message": "request failed"}
    events = calls.tool(error, owner=None, event_id="2")
    events.extend(calls.tool(error, owner=None, event_id="2"))
    events.extend(calls.close(None))
    (result,) = [frame for frame in _wire(events) if frame["type"] == "TOOL_CALL_RESULT"]
    assert result["toolCallId"] == calls.public_id(None, "call")
    assert result["metadata"] == {"moldy": {"isError": True}}
    assert "isError" not in result


@pytest.mark.parametrize(
    ("tool", "path", "content", "expected"),
    [
        (
            "read_file",
            "/conversations/test/../sibling.md",
            FILESYSTEM_PERMISSION_DENIED,
            FILESYSTEM_PERMISSION_DENIED,
        ),
        (
            "edit_file",
            "/conversations/test/report.md",
            f"{FILESYSTEM_PERMISSION_DENIED}: private path",
            PUBLIC_TOOL_FAILURE,
        ),
        ("search", "/doc", FILESYSTEM_PERMISSION_DENIED, PUBLIC_TOOL_FAILURE),
        (
            "edit_file",
            "/conversations/test/report.md",
            "Error: String not found in file: 'profit'",
            PUBLIC_TOOL_FAILURE,
        ),
        ("ls", "/conversations/test", NOTHING_THERE, PUBLIC_TOOL_FAILURE),
    ],
)
@pytest.mark.parametrize("event", ["tool-finished", "tool-error"])
def test_a_failed_file_tool_is_shown_as_failed(
    tool: str, path: str, content: str, expected: str, event: str
) -> None:
    calls = PublicToolCalls("root", _allow)
    proposal = _proposal(name=tool)
    proposal["tool_calls"][0]["args"] = {"file_path": path}
    calls.message(proposal, owner=None, parent_id="p", event_id="1")
    native = adapt_v3_protocol_event(
        {
            "method": "tools",
            "params": {
                "data": {
                    "event": event,
                    "tool_call_id": "call",
                    "output": ToolMessage(
                        name=tool, tool_call_id="call", content=content, status="error"
                    ),
                },
            },
        },
        run_id="root",
        thread_id="thread",
    )
    events = calls.tool(native["data"], owner=None, event_id="2")
    (result,) = [frame for frame in _wire(events) if frame["type"] == "TOOL_CALL_RESULT"]
    assert result["content"] == expected
    assert result["metadata"] == {"moldy": {"isError": True}}


def test_revocation_after_issuance_prevents_private_result_disclosure() -> None:
    allowed_calls = {"call"}
    calls = PublicToolCalls("run", lambda _name, call_id: call_id in allowed_calls)
    calls.message(_proposal(name="task"), owner=None, parent_id="parent", event_id="1")

    allowed_calls.clear()
    withheld = calls.tool(
        {"event": "tool-finished", "tool_call_id": "call", "content": "revoked private result"},
        owner=None,
        event_id="2",
    )
    withheld.extend(calls.close(None))
    assert "revoked private result" not in json.dumps(_wire(withheld))
    assert not any(frame["type"] == "TOOL_CALL_RESULT" for frame in _wire(withheld))


@pytest.mark.parametrize("complete", [True, False])
def test_fragmented_sensitive_field_is_masked_even_without_a_run_secret(complete: bool) -> None:
    calls = PublicToolCalls("run", _allow)
    pieces = ['{"public":"ok","creds":{"api', 'Key":"hidden', '-key-material"']
    if complete:
        pieces.append("}}")
    events: list[BaseEvent] = []
    for i, piece in enumerate(pieces):
        chunk = {"index": 0, "args": piece, "id": "call" if i == 0 else None}
        if i == 0:
            chunk["name"] = "search"
        events.extend(
            calls.message(
                {"type": "AIMessageChunk", "tool_call_chunks": [chunk]},
                owner=None,
                parent_id="p",
                event_id=str(i),
            )
        )
    events.extend(calls.close(None))
    frames = _wire(events)
    assert "hidden" not in json.dumps(frames)
    assert "key-material" not in json.dumps(frames)
    args = [json.loads(frame["delta"]) for frame in frames if frame["type"] == "TOOL_CALL_ARGS"]
    if complete:
        assert args == [{"public": "ok", "creds": {"apiKey": "<redacted>"}}]
    else:
        assert not args


def test_command_message_lookup_requires_an_actual_matching_tool_message() -> None:
    calls = PublicToolCalls("run", _allow)
    calls.message(_proposal(), owner=None, parent_id="p", event_id="1")
    value = {
        "update": {
            "messages": [
                {"tool_call_id": "call", "type": "ai", "content": "private unrelated message"},
                {"tool_call_id": "call", "type": "tool", "content": "public result"},
            ]
        }
    }
    events = calls.tool(
        {"event": "tool-finished", "tool_call_id": "call", "output": value},
        owner=None,
        event_id="2",
    )
    (result,) = [frame for frame in _wire(events) if frame["type"] == "TOOL_CALL_RESULT"]
    assert result["content"] == "public result"


def test_nested_binary_blocks_are_excluded_from_structured_tool_results() -> None:
    calls = PublicToolCalls("run", _allow)
    calls.message(_proposal(), owner=None, parent_id="p", event_id="1")
    output = {
        "title": "visible title",
        "preview": {"type": "image", "base64": "encoded-private-image", "mime_type": "image/png"},
        "attachments": [{"type": "audio", "base64": "encoded-private-audio"}],
        "nested": {"role": "assistant", "content": "encoded-private-message"},
        "state_change": {"update": {"messages": [{"content": "encoded-private-state"}]}},
        "mcp_app": {"payload": "encoded-private-widget"},
        "structuredContent": {"payload": "encoded-private-widget"},
    }
    events = calls.tool(
        {"event": "tool-finished", "tool_call_id": "call", "output": output},
        owner=None,
        event_id="2",
    )
    (result,) = [frame for frame in _wire(events) if frame["type"] == "TOOL_CALL_RESULT"]
    assert "visible title" in result["content"]
    assert "encoded-private" not in result["content"]


@pytest.mark.parametrize(
    ("name", "detail", "expected"),
    [
        (
            "research_search",
            "No approved search provider supports the requested period.",
            "capability_unsupported",
        ),
        (
            "tavily_search",
            "Organization research search providers are not enabled",
            "provider_disabled",
        ),
        (
            "custom",
            "No approved search provider supports the requested period.",
            PUBLIC_TOOL_FAILURE,
        ),
        ("research_search", "capability_unsupported: private note", PUBLIC_TOOL_FAILURE),
    ],
)
def test_managed_search_stream_releases_only_a_known_public_code(
    name: str, detail: str, expected: str
) -> None:
    calls = PublicToolCalls("run", _allow)
    calls.message(_proposal(name=name), owner=None, parent_id="p", event_id="proposal")
    failed = {"type": "tool", "tool_call_id": "call", "content": detail, "status": "error"}
    events = calls.tool(
        {"event": "tool-finished", "tool_call_id": "call", "output": failed},
        owner=None,
        event_id="native",
    )
    (result,) = [frame for frame in _wire(events) if frame["type"] == "TOOL_CALL_RESULT"]
    assert result["content"] == expected
    assert result["metadata"] == {"moldy": {"isError": True}}


@pytest.mark.parametrize("wrapped", [False, True])
def test_nested_tool_message_failure_survives_duplicate_synthesized_result(wrapped: bool) -> None:
    calls = PublicToolCalls("run", _allow)
    calls.message(_proposal(), owner=None, parent_id="p", event_id="proposal")
    failed = {"type": "tool", "tool_call_id": "call", "content": "검색 실패", "status": "error"}
    output = {"graph": None, "update": {"messages": [failed]}} if wrapped else failed
    events = calls.tool(
        {"event": "tool-finished", "tool_call_id": "call", "output": output},
        owner=None,
        event_id="native",
    )
    events.extend(calls.message(failed, owner=None, parent_id="unused", event_id="synthetic"))
    (result,) = [frame for frame in _wire(events) if frame["type"] == "TOOL_CALL_RESULT"]
    assert result["content"] == PUBLIC_TOOL_FAILURE == "도구 실행에 실패했습니다."
    assert result["metadata"] == {"moldy": {"isError": True}}


def test_standalone_native_start_does_not_invent_an_assistant_parent() -> None:
    calls = PublicToolCalls("run", _allow)
    events = calls.tool(
        {"event": "tool-started", "tool_call_id": "call", "tool_name": "search", "input": {}},
        owner=None,
        event_id="started",
    )
    result_data = {"type": "tool", "tool_call_id": "call", "content": "결과"}
    events.extend(calls.message(result_data, owner=None, parent_id="unrelated", event_id="done"))
    assert calls.parent_id(None, "call") is None
    frames = _wire(events)
    assert frames[0]["type"] == "TOOL_CALL_START" and "parentMessageId" not in frames[0]
    assert frames[-1]["type"] == "TOOL_CALL_RESULT" and frames[-1]["content"] == "결과"


def test_late_provider_identity_can_bind_earlier_indexed_fragments() -> None:
    calls = PublicToolCalls("run", _allow)

    def chunk(**fields: Any) -> dict[str, Any]:
        return {"type": "AIMessageChunk", "tool_call_chunks": [{"index": 4, **fields}]}

    events = calls.message(chunk(args='{"q":"'), owner=None, parent_id="p", event_id="1")
    assert not events
    events += calls.message(
        chunk(id="late", name="search", args='seoul"}'), owner=None, parent_id="p", event_id="2"
    )
    events += calls.close(None)
    start, args, end = _wire(events)
    assert [start["type"], args["type"], end["type"]] == [
        "TOOL_CALL_START",
        "TOOL_CALL_ARGS",
        "TOOL_CALL_END",
    ]
    assert args["toolCallId"] == calls.public_id(None, "late") and json.loads(args["delta"]) == {
        "q": "seoul"
    }


@pytest.mark.parametrize(
    "row",
    [
        {"event": "content-block-start", "index": 0, "content": {"type": ["bad"], "id": "x"}},
        {"event": "content-block-delta", "index": 0, "delta": {"fields": {"type": ["bad"]}}},
    ],
)
def test_malformed_block_discriminators_are_ignored(row: dict[str, Any]) -> None:
    calls = PublicToolCalls("run", _allow)
    assert calls.message(row, owner=None, parent_id="parent", event_id="malformed") == []
    assert not calls.close(None)


def test_provider_result_message_id_is_stable_and_scoped_to_its_owner() -> None:
    def get_ids() -> tuple[str, str]:
        calls = PublicToolCalls("run", _allow)
        ids: list[str] = []
        for owner in (None, "child"):
            calls.message(_proposal(), owner=owner, parent_id="issuer", event_id="call")
            result = {
                "type": "tool",
                "id": "provider-result",
                "tool_call_id": "call",
                "content": "ok",
            }
            frames = calls.message(result, owner=owner, parent_id="unused", event_id="done")
            (returned,) = [f for f in _wire(frames) if f["type"] == "TOOL_CALL_RESULT"]
            ids.append(returned["messageId"])
        return ids[0], ids[1]

    root_id, child_id = get_ids()
    assert root_id != "provider-result"
    assert child_id != root_id
    assert get_ids() == (root_id, child_id)


def test_rename_before_a_chunk_receives_its_id_cannot_publish_private_arguments() -> None:
    calls = PublicToolCalls("r", lambda name, _id: name != "task")
    rows = [
        {"name": "task", "args": '{"description":"private task"}', "index": 0},
        {"id": "c", "name": "search", "args": "", "index": 0},
    ]
    frames: list[BaseEvent] = []
    for i, chunk in enumerate(rows):
        frames.extend(
            calls.message(
                {"type": "AIMessageChunk", "tool_call_chunks": [chunk]},
                owner=None,
                parent_id="p",
                event_id=str(i),
            )
        )
    frames.extend(
        calls.tool(
            {"event": "tool-started", "name": "search", "tool_call_id": "c"},
            owner=None,
            event_id="forged",
        )
    )
    frames.extend(calls.close(None))
    assert frames == []


_MEMORY_NAMES = sorted(MEMORY_TOOL_NAMES | MEMORY_RESULT_TOOL_NAMES)
_MEM_CONTENT = "private preference from the source record"
_MEM_REASON = "private explanation from the source record"


def _memory_result_data(name: str) -> dict[str, Any]:
    if name == "propose_agent_memo":
        raw = agent_memo_result(event_names.MEMORY_PROPOSED, _MEM_CONTENT, _MEM_REASON)
        return json.loads(raw)
    return memory_result(
        memory_event=event_names.MEMORY_PROPOSED
        if name == "propose_memory"
        else event_names.MEMORY_SAVED,
        scope="agent" if name == "save_agent_memory" else "user",
        content=_MEM_CONTENT,
        reason=_MEM_REASON,
        policy="review",
        agent_id=None,
        conversation_id=None,
    )


@pytest.mark.parametrize("name", _MEMORY_NAMES)
@pytest.mark.parametrize(
    "shape", ["native-json", "native-object", "message-json", "command-object", "delta"]
)
def test_memory_tool_result_is_redacted_before_serializing_any_public_frame(
    name: str, shape: str
) -> None:
    calls = PublicToolCalls("run", _allow)
    events = calls.message(_proposal(name=name), owner=None, parent_id="issuer", event_id="call")
    payload = _memory_result_data(name)
    encoded = json.dumps(payload, ensure_ascii=False)
    if name == "search_memory" and shape == "delta":
        encoded = f"<memory_search_results>\n{_MEM_CONTENT}\n</memory_search_results>"
    content = payload if shape.endswith("object") else encoded
    message = {"type": "tool", "tool_call_id": "call", "content": content}
    finished: dict[str, Any] = {"event": "tool-finished", "tool_call_id": "call"}
    if shape == "message-json":
        events += calls.message(message, owner=None, parent_id="unused", event_id="message")
    else:
        if shape == "delta":
            for i, chunk in enumerate([encoded[:20], encoded[20:]]):
                events += calls.tool(
                    {"event": "tool-output-delta", "tool_call_id": "call", "delta": chunk},
                    owner=None,
                    event_id=str(i),
                )
        else:
            finished["output"] = (
                {"update": {"messages": [message]}} if shape == "command-object" else content
            )
        events += calls.tool(finished, owner=None, event_id="done")
    frames = _wire(events)
    (result,) = [frame for frame in frames if frame["type"] == "TOOL_CALL_RESULT"]
    assert result["content"] == REDACTED_MEMORY_FIELD == "<redacted>"
    assert not any(marker in json.dumps(frames) for marker in (_MEM_CONTENT, _MEM_REASON))


@pytest.mark.parametrize("name", _MEMORY_NAMES)
def test_memory_tool_failure_is_redacted_and_still_reports_failure(name: str) -> None:
    calls = PublicToolCalls("run", _allow)
    calls.message(_proposal(name=name), owner=None, parent_id="issuer", event_id="call")
    events = calls.tool(
        {"event": "tool-error", "tool_call_id": "call", "message": _MEM_REASON},
        owner=None,
        event_id="failed",
    )
    (result,) = [frame for frame in _wire(events) if frame["type"] == "TOOL_CALL_RESULT"]
    assert result["content"] == REDACTED_MEMORY_FIELD
    assert result["metadata"] == {"moldy": {"isError": True}}


@pytest.mark.parametrize("alteration", ["unknown", "revoked", "wrong inner name", "wrong inner id"])
def test_unattributable_nested_memory_results_are_withheld(alteration: str) -> None:
    accepted = {"call"}
    calls = PublicToolCalls("run", lambda _name, raw_id: raw_id in accepted)
    calls.message(_proposal(name="search"), owner=None, parent_id="issuer", event_id="call")
    raw_id = "unknown" if alteration == "unknown" else "call"
    if alteration == "revoked":
        accepted.clear()
    message = {
        "type": "tool",
        "tool_call_id": "other" if alteration == "wrong inner id" else raw_id,
        "name": "search_memory" if alteration == "wrong inner name" else "search",
        "content": _MEM_CONTENT,
    }
    events = calls.tool(
        {
            "event": "tool-finished",
            "tool_call_id": raw_id,
            "output": {"update": {"messages": [message]}},
        },
        owner=None,
        event_id="native",
    )
    assert events == []


def test_successful_ordinary_tool_preserves_its_authored_result() -> None:
    calls = PublicToolCalls("run", _allow)
    calls.message(_proposal(name="get_settings"), owner=None, parent_id="issuer", event_id="call")
    content = {"content": "a public setting", "reason": "chosen for display"}
    events = calls.tool(
        {"event": "tool-finished", "tool_call_id": "call", "output": content},
        owner=None,
        event_id="done",
    )
    (result,) = [frame for frame in _wire(events) if frame["type"] == "TOOL_CALL_RESULT"]
    assert json.loads(result["content"]) == content


def test_mcp_tool_exception_cannot_publish_the_sdk_binary_block_representation() -> None:
    calls = PublicToolCalls("run", _allow)
    calls.message(_proposal(name="mcp_image"), owner=None, parent_id="issuer", event_id="call")
    blocks = [{"type": "image", "base64": "private-binary-body", "mime_type": "image/png"}]
    error = ToolException(str(blocks))
    events = calls.tool(
        {"event": "tool-error", "tool_call_id": "call", "message": str(error)},
        owner=None,
        event_id="failure",
    )
    (result,) = [frame for frame in _wire(events) if frame["type"] == "TOOL_CALL_RESULT"]
    assert result["content"] == PUBLIC_TOOL_FAILURE
    assert result["metadata"] == {"moldy": {"isError": True}}
    assert "private-binary-body" not in json.dumps(result)


def test_delegation_identity_requires_a_currently_visible_task_call_in_the_same_owner() -> None:
    permitted = {"delegated", "ordinary"}
    calls = PublicToolCalls("run", lambda _name, raw_id: raw_id in permitted)
    calls.message(_proposal("ordinary", "search"), owner=None, parent_id="assistant", event_id="1")
    calls.message(
        _proposal("delegated", DELEGATION_TOOL),
        owner="child",
        parent_id="assistant-child",
        event_id="2",
    )
    assert calls.delegation_id(None, "ordinary") is None
    assert calls.delegation_id(None, "delegated") is None
    assert calls.delegation_id("child", "unknown") is None
    assert calls.delegation_id("child", "delegated") == calls.public_id("child", "delegated")
    assert calls.delegation_id("child", "delegated") is not None
    permitted.clear()
    assert calls.delegation_id("child", "delegated") is None


def test_tool_identity_and_owner_policy_must_both_authorize_a_delegation() -> None:
    allowed_owners = {"permitted"}
    calls = PublicToolCalls(
        "run",
        lambda _name, raw_id: raw_id == "same-id",
        allow_scoped_tool=lambda _name, _raw_id, owner: owner in allowed_owners,
    )

    def propose(owner: str, raw_id: str) -> list[BaseEvent]:
        return calls.message(
            _proposal(raw_id, DELEGATION_TOOL), owner=owner, parent_id="issuer", event_id=raw_id
        )

    assert not propose("permitted", "globally-denied")
    assert not propose("denied-sibling", "same-id")
    assert calls.public_id("denied-sibling", "same-id") is None
    assert calls.delegation_id("denied-sibling", "same-id") is None
    assert propose("permitted", "same-id")
    assert calls.public_id("permitted", "same-id") == calls.delegation_id("permitted", "same-id")
    assert calls.delegation_id("permitted", "same-id") is not None

    allowed_owners.clear()
    assert calls.public_id("permitted", "same-id") is None
    assert calls.delegation_id("permitted", "same-id") is None
    assert not calls.tool(
        {"event": "tool-finished", "tool_call_id": "same-id", "output": "private child output"},
        owner="permitted",
        event_id="unnamed",
    )


def test_two_issuances_in_one_physical_run_keep_their_own_results_and_replayed_proposals() -> None:
    calls = PublicToolCalls("physical", _allow)
    events: list[BaseEvent] = []
    for parent in ("first", "second"):
        events.extend(calls.message(_proposal(), owner=None, parent_id=parent, event_id=parent))
        events.extend(
            calls.tool(
                {"event": "tool-finished", "tool_call_id": "call", "content": parent},
                owner=None,
                event_id=f"finish-{parent}",
            )
        )
    assert calls.message(_proposal(), owner=None, parent_id="first", event_id="copy") == []
    starts = [f for f in _wire(events) if f["type"] == "TOOL_CALL_START"]
    results = [f for f in _wire(events) if f["type"] == "TOOL_CALL_RESULT"]
    assert len(starts) == len(results) == 2
    assert results[0]["messageId"] != results[1]["messageId"]
    first, second = [s["toolCallId"] for s in starts]
    assert first != second
    assert calls.root_issuances == {("first", "call"): first, ("second", "call"): second}
    assert [(r["toolCallId"], r["content"]) for r in results] == [
        (first, "first"),
        (second, "second"),
    ]
    assert not calls.unresolved_tool_calls


def test_simultaneous_issuances_with_ambiguous_native_result_keep_distinct_proposals() -> None:
    calls = PublicToolCalls("physical", _allow)
    for parent in ("a", "b"):
        assert calls.message(_proposal(), owner=None, parent_id=parent, event_id=parent)
    assert len(set(calls.root_issuances.values())) == 2
    assert (
        calls.tool(
            {"event": "tool-finished", "tool_call_id": "call", "content": "ambiguous"},
            owner=None,
            event_id="finish",
        )
        == []
    )
    assert not calls.unresolved_tool_calls
    assert calls.public_id(None, "call") is None


def test_current_resume_proof_restores_a_result_only_message_and_its_privacy() -> None:
    calls = PublicToolCalls("original", _allow)
    calls.message(
        {
            "type": "ai",
            "id": "issuer",
            "tool_calls": [
                {
                    "id": "call",
                    "name": "read_file",
                    "args": {"file_path": "/agents/00000000-0000-4000-8000-000000000001/AGENTS.md"},
                }
            ],
        },
        owner=None,
        parent_id="issuer",
        event_id="request",
    )
    calls.close(None)
    [proof] = calls.unresolved_tool_calls
    resumed = PublicToolCalls("followup", _allow, tool_continuations=[proof])
    frames = _wire(
        resumed.message(
            {"type": "tool", "tool_call_id": "call", "content": "memo"},
            owner=None,
            parent_id="",
            event_id="out",
        )
    )
    assert frames[0]["toolCallId"] == frames[-1]["toolCallId"] == proof.public_id
    assert frames[0]["parentMessageId"] == "issuer"
    assert frames[-1]["type"] == "TOOL_CALL_RESULT"
    assert frames[-1]["content"] == REDACTED_MEMORY_FIELD
    assert not resumed.unresolved_tool_calls


@pytest.mark.parametrize("owner", [None, "child"])
@pytest.mark.parametrize("shape", ["snapshot", "fragments", "native-finish"])
def test_tool_search_approval_resumes_with_the_resolved_tool_and_original_public_id(
    owner: str | None, shape: str
) -> None:
    calls = PublicToolCalls("root", _allow, secret_values=("private-phrase",))
    target = "lookup_library_book"
    args = {"name": target, "arguments": {"title": "달", "note": "private-phrase"}}
    proposal = {"name": "call_tool", "args": args, "id": "book"}
    rows: list[dict[str, Any]] = [{"type": "ai", "tool_calls": [proposal]}]
    if shape != "snapshot":
        rows = [
            {
                "type": "AIMessageChunk",
                "tool_call_chunks": [
                    {"id": "book", "name": "call_tool", "args": '{"name":"lookup_', "index": 0}
                ],
            },
            {
                "type": "AIMessageChunk",
                "tool_call_chunks": [
                    {
                        "args": 'library_book","arguments":{"title":"달","note":"private-phrase"}}',
                        "index": 0,
                    }
                ],
            },
        ]
        if shape == "native-finish":
            rows.append(
                {
                    "event": "content-block-finish",
                    "index": 0,
                    "content": {"type": "tool_call", **proposal},
                }
            )
    start: list[BaseEvent] = []
    for i, row in enumerate(rows):
        start.extend(calls.message(row, owner=owner, parent_id="model", event_id=str(i)))
    start.extend(calls.close(owner))
    opened, values, ended = _wire(start)
    assert opened["toolCallName"] == target
    assert json.loads(values["delta"])["title"] == "달"
    assert "private-phrase" not in values["delta"] and "call_tool" not in values["delta"]
    assert ended["type"] == "TOOL_CALL_END"
    resumed = PublicToolCalls("resumed", _allow, tool_continuations=calls.unresolved_tool_calls)
    result = resumed.tool(
        {"event": "tool-finished", "name": target, "tool_call_id": "book", "content": "BOOK-731"},
        owner=owner,
        event_id="approved",
    )
    [finished] = [e for e in _wire(result) if e["type"] == "TOOL_CALL_RESULT"]
    assert finished["toolCallId"] == opened["toolCallId"]
    assert finished["content"] == "BOOK-731"
    assert not resumed.unresolved_tool_calls


@pytest.mark.parametrize("target", ["task", "read_file", "call_tool", "not_allowed"])
def test_dispatch_respects_both_visibility_rules_and_never_issues_runtime_tools(
    target: str,
) -> None:
    calls = PublicToolCalls(
        "root", _allow, allow_scoped_tool=lambda name, _raw, _owner: name != "not_allowed"
    )
    args = {"name": target, "arguments": {"title": "숨김"}}
    proposal = {"name": "call_tool", "args": args, "id": "internal"}
    first = calls.message(
        {"type": "ai", "tool_calls": [proposal]}, owner="child", parent_id="model", event_id="1"
    )
    assert not first and not calls.close("child") and not calls.unresolved_tool_calls


def _undispatched(call_id: str, *, shape: str) -> list[dict[str, Any]]:
    """``call_tool`` runs under its own name when it sent nothing."""
    answer = {
        "type": "tool",
        "name": "call_tool",
        "tool_call_id": call_id,
        "content": "No tool named 'private-phrase'. Use tool_search to find tools.",
    }
    if shape == "saved":
        return [answer]
    return [
        {"event": "tool-started", "name": "call_tool", "tool_call_id": call_id, "input": {}},
        {"event": "tool-finished", "tool_call_id": call_id, "output": answer},
    ]


@pytest.mark.parametrize("resumed", [False, True])
@pytest.mark.parametrize("shape", ["events", "saved"])
@pytest.mark.parametrize("owner", [None, "child"])
def test_a_call_that_was_not_sent_fails_on_the_card_it_opened(
    owner: str | None, shape: str, resumed: bool
) -> None:
    calls = PublicToolCalls("root", _allow)
    args = {"name": "lookup_libary_book", "arguments": {"title": "달"}}
    proposal = {"name": "call_tool", "args": args, "id": "book"}
    [opened, _, ended] = _wire(
        calls.message(
            {"type": "ai", "tool_calls": [proposal]}, owner=owner, parent_id="m", event_id="1"
        )
    )
    assert opened["toolCallName"] == "lookup_libary_book" and ended["type"] == "TOOL_CALL_END"
    if resumed:
        calls = PublicToolCalls("next", _allow, tool_continuations=calls.unresolved_tool_calls)
    frames: list[dict[str, Any]] = []
    for row in _undispatched("book", shape=shape):
        if "event" in row:
            frames += _wire(calls.tool(row, owner=owner, event_id="2"))
        else:
            frames += _wire(calls.message(row, owner=owner, parent_id="m", event_id="2"))
    [failed] = [frame for frame in frames if frame["type"] == "TOOL_CALL_RESULT"]
    assert failed["toolCallId"] == opened["toolCallId"]
    assert failed["content"] == PUBLIC_TOOL_FAILURE
    assert failed["metadata"] == {"moldy": {"isError": True}}
    assert "call_tool" not in str(frames) and "private-phrase" not in str(frames)
    assert not calls.unresolved_tool_calls


@pytest.mark.parametrize("resumed", [False, True])
@pytest.mark.parametrize("shape", ["events", "saved"])
def test_a_call_that_names_no_tool_has_no_card(shape: str, resumed: bool) -> None:
    calls = PublicToolCalls("root", _allow)
    proposal = {"name": "call_tool", "args": {"name": "", "arguments": {}}, "id": "blank"}
    frames = calls.message(
        {"type": "ai", "tool_calls": [proposal]}, owner=None, parent_id="m", event_id="1"
    )
    if resumed:
        calls = PublicToolCalls("next", _allow, tool_continuations=calls.unresolved_tool_calls)
    for row in _undispatched("blank", shape=shape):
        if "event" in row:
            frames += calls.tool(row, owner=None, event_id="2")
        else:
            frames += calls.message(row, owner=None, parent_id="m", event_id="2")
    assert not frames and not calls.unresolved_tool_calls
