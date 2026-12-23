from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from deepagents import create_deep_agent
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, ToolMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import e2e_scripted_model
from app.agent_runtime.e2e_langgraph_v3_script import (
    LANGGRAPH_V3_SECRET_TOOL_ARG_VALUE,
    LANGGRAPH_V3_SECRET_TOOL_ARGS_REQUEST,
)
from app.agent_runtime.e2e_room_progress_script import (
    ROOM_PROGRESS_EMAIL,
    ROOM_PROGRESS_EXPECTED,
    ROOM_PROGRESS_MARKER,
    ROOM_PROGRESS_PARTS,
)
from app.agent_runtime.e2e_runtime_filesystem_policy_script import (
    RUNTIME_FILESYSTEM_ARTIFACT_CONTENT,
    RUNTIME_FILESYSTEM_ARTIFACT_FINAL_CONTENT,
    RUNTIME_FILESYSTEM_ARTIFACT_NAME,
    RUNTIME_FILESYSTEM_ARTIFACT_WRITE_MARKER,
    RUNTIME_FILESYSTEM_INSPECT_FINAL_CONTENT,
    RUNTIME_FILESYSTEM_INSPECT_MARKER,
)
from app.agent_runtime.e2e_runtime_todo_policy_script import (
    RUNTIME_TODO_POLICY_FINAL_CONTENT,
    RUNTIME_TODO_POLICY_MARKER,
    RUNTIME_TODO_POLICY_TOOL_CALL_ID,
    runtime_todo_policy_tool_call_id,
)
from app.agent_runtime.e2e_scripted_model import (
    ASK_USER_FRUIT_FINAL_CONTENT,
    ASK_USER_FRUIT_MARKER,
    ASK_USER_FRUIT_PREFACE_CONTENT,
    ASK_USER_FRUIT_TOOL_ARGS,
    ASK_USER_FRUIT_TOOL_CALL_ID,
    CHAT_RICH_OUTPUT_CONTENT,
    CHAT_RICH_OUTPUT_PROMPT,
    CONVERSATION_GATE_MARKER,
    CONVERSATION_GATE_PARTS,
    DAILY_GREETING_CONTENT,
    DAILY_GREETING_MARKER,
    HITL_APPROVAL_MARKER,
    HITL_EDIT_MARKER,
    HITL_EDIT_TOOL_CALL,
    HITL_MULTI_MARKER,
    HITL_MULTI_TOOL_CALLS,
    HITL_REJECTED_ACK_CONTENT,
    SCRIPTED_DOCUMENT_COMMANDS,
    SEARCH_GROUP_COUNT,
    SEARCH_GROUP_FINAL_CONTENT,
    SEARCH_GROUP_MARKER,
    SEARCH_GROUP_QUERIES,
    SEARCH_GROUP_SOURCE_COUNT,
    SEARCH_GROUP_TOOL,
    TOKEN_USAGE_CONTENT,
    TOOL_GROUP_FINAL_CONTENT,
    TOOL_GROUP_GROUPED_COUNT,
    TOOL_GROUP_GROUPED_TOOL,
    TOOL_GROUP_MARKER,
    TOOL_GROUP_SEPARATE_TOOL,
    E2EScriptedChatModel,
)
from app.config import settings
from app.models.model import Model
from app.seed.e2e_examples import EXAMPLES
from app.seed.e2e_scripted_model import (
    E2E_SCRIPTED_MODEL_NAME,
    E2E_SCRIPTED_PROVIDER,
    seed_e2e_scripted_model,
)


@pytest.mark.parametrize(
    ("selector", "expected"),
    [
        ("E2E_TOKEN_USAGE_STREAM_ROOMS_RUNTIME_CLAIM", TOKEN_USAGE_CONTENT),
        ("E2E_UNRECOGNIZED", "E2E scripted document model is ready."),
        ("E2E_ERROR", "E2E scripted document model is ready."),
    ],
)
def test_room_fixture_selects_only_known_scripts_without_editing_input(
    selector: str, expected: str
) -> None:
    original = "Synthetic room assignment."
    agent = SystemMessage(content=f"<rooms-acceptance-script>{selector}</rooms-acceptance-script>")
    human = HumanMessage(content=original)
    model = E2EScriptedChatModel()
    assert model.invoke([agent, human]).content == expected
    assert human.content == original


def test_e2e_scripted_model_emits_execute_in_skill_tool_call() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted")

    result = model.invoke([HumanMessage(content="E2E_DOCX 문서를 생성해줘")])

    assert result.tool_calls == [
        {
            "name": "execute_in_skill",
            "args": {
                "skill_directory": "/skills/docx-document",
                "command": (
                    "node scripts/create_docx.cjs --input examples/e2e-docx.json "
                    "--output moldy-docx-demo.docx"
                ),
            },
            "id": "call_e2e_docx",
            "type": "tool_call",
        }
    ]


def test_e2e_scripted_model_error_marker_raises_on_invoke() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted")

    with pytest.raises(RuntimeError, match="error simulation"):
        model.invoke([HumanMessage(content="E2E_ERROR 강제 실패 시나리오")])


def test_e2e_scripted_model_error_marker_raises_on_stream() -> None:
    model = E2EScriptedChatModel(
        model="document-artifact-scripted",
        slow_stream_delay_seconds=0,
    )

    with pytest.raises(RuntimeError, match="error simulation"):
        list(model.stream([HumanMessage(content="E2E_ERROR")]))


def test_e2e_scripted_model_inspect_policy_reads_searches_and_denies_escape() -> None:
    """The inspect fixture only consumes the read-only filesystem surface."""
    thread_id = "00000000-0000-4000-8000-000000000111"
    workspace = f"/conversations/{thread_id}"
    skill_file = f"/runtime/{thread_id}/skills/e2e-inspect-input/SKILL.md"
    skill_directory = skill_file.removesuffix("/SKILL.md")
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": name} for name in ("ls", "read_file", "glob", "grep")]
    )
    messages: list[BaseMessage] = [
        HumanMessage(content=f"{RUNTIME_FILESYSTEM_INSPECT_MARKER} mounted {skill_file}")
    ]

    first = model.invoke(messages)
    assert [(call["id"], call["name"], call["args"]) for call in first.tool_calls] == [
        ("call_e2e_runtime_inspect_ls", "ls", {"path": skill_directory}),
    ]

    messages.append(ToolMessage(content="[]", tool_call_id="call_e2e_runtime_inspect_ls"))
    second = model.invoke(messages)
    assert [(call["id"], call["name"], call["args"]) for call in second.tool_calls] == [
        (
            "call_e2e_runtime_inspect_glob",
            "glob",
            {"pattern": "SKILL.md", "path": skill_directory},
        ),
    ]

    messages.append(ToolMessage(content="[]", tool_call_id="call_e2e_runtime_inspect_glob"))
    third = model.invoke(messages)
    assert [(call["id"], call["name"], call["args"]) for call in third.tool_calls] == [
        (
            "call_e2e_runtime_inspect_grep",
            "grep",
            {"pattern": RUNTIME_FILESYSTEM_INSPECT_MARKER, "path": skill_directory},
        ),
    ]

    messages.append(ToolMessage(content="[]", tool_call_id="call_e2e_runtime_inspect_grep"))
    fourth = model.invoke(messages)
    assert [(call["id"], call["name"], call["args"]) for call in fourth.tool_calls] == [
        (
            "call_e2e_runtime_inspect_read",
            "read_file",
            {"file_path": skill_file},
        ),
    ]

    messages.append(
        ToolMessage(
            content=RUNTIME_FILESYSTEM_INSPECT_MARKER, tool_call_id="call_e2e_runtime_inspect_read"
        )
    )
    fifth = model.invoke(messages)
    assert [(call["id"], call["name"], call["args"]) for call in fifth.tool_calls] == [
        (
            "call_e2e_runtime_inspect_write_denied",
            "write_file",
            {
                "file_path": f"{workspace}/inspect-denied.md",
                "content": "E2E inspect write must be denied.",
            },
        ),
    ]

    messages.append(
        ToolMessage(
            content="Error: write_file is not a valid tool",
            tool_call_id="call_e2e_runtime_inspect_write_denied",
            status="error",
        )
    )
    escape = model.invoke(messages)
    assert [(call["id"], call["name"], call["args"]) for call in escape.tool_calls] == [
        (
            "call_e2e_runtime_inspect_sibling_escape",
            "read_file",
            {"file_path": f"{skill_directory}/../sibling/SKILL.md"},
        ),
    ]

    messages.append(
        ToolMessage(
            content="Error: filesystem permission denied",
            tool_call_id="call_e2e_runtime_inspect_sibling_escape",
            status="error",
        )
    )
    final = model.invoke(messages)
    assert final.tool_calls == []
    assert final.content == RUNTIME_FILESYSTEM_INSPECT_FINAL_CONTENT


def test_e2e_scripted_model_artifact_policy_writes_edits_reads_and_denies_escape() -> None:
    """The artifact-write fixture uses only a conversation-owned artifact path."""
    thread_id = "00000000-0000-4000-8000-000000000222"
    workspace = f"/conversations/{thread_id}"
    artifact_path = f"{workspace}/{RUNTIME_FILESYSTEM_ARTIFACT_NAME}"
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": name} for name in ("ls", "read_file", "write_file", "edit_file", "glob", "grep")]
    )
    messages: list[BaseMessage] = [
        HumanMessage(content=f"{RUNTIME_FILESYSTEM_ARTIFACT_WRITE_MARKER} {workspace}/")
    ]

    write = model.invoke(messages)
    assert [(call["id"], call["name"], call["args"]) for call in write.tool_calls] == [
        (
            "call_e2e_runtime_artifact_write",
            "write_file",
            {"file_path": artifact_path, "content": RUNTIME_FILESYSTEM_ARTIFACT_CONTENT},
        ),
    ]

    messages.append(ToolMessage(content="updated", tool_call_id="call_e2e_runtime_artifact_write"))
    edit = model.invoke(messages)
    assert [(call["id"], call["name"], call["args"]) for call in edit.tool_calls] == [
        (
            "call_e2e_runtime_artifact_edit",
            "edit_file",
            {
                "file_path": artifact_path,
                "old_string": RUNTIME_FILESYSTEM_ARTIFACT_CONTENT,
                "new_string": RUNTIME_FILESYSTEM_ARTIFACT_FINAL_CONTENT,
            },
        ),
    ]

    messages.append(ToolMessage(content="edited", tool_call_id="call_e2e_runtime_artifact_edit"))
    read = model.invoke(messages)
    assert [(call["id"], call["name"], call["args"]) for call in read.tool_calls] == [
        ("call_e2e_runtime_artifact_read", "read_file", {"file_path": artifact_path}),
    ]

    messages.append(
        ToolMessage(
            content=RUNTIME_FILESYSTEM_ARTIFACT_FINAL_CONTENT,
            tool_call_id="call_e2e_runtime_artifact_read",
        )
    )
    listed = model.invoke(messages)
    assert [(call["id"], call["name"], call["args"]) for call in listed.tool_calls] == [
        ("call_e2e_runtime_artifact_ls", "ls", {"path": workspace}),
    ]

    messages.append(ToolMessage(content="[]", tool_call_id="call_e2e_runtime_artifact_ls"))
    edit_escape = model.invoke(messages)
    assert [(call["id"], call["name"], call["args"]) for call in edit_escape.tool_calls] == [
        (
            "call_e2e_runtime_artifact_edit_escape",
            "edit_file",
            {
                "file_path": "/conversations/00000000-0000-4000-8000-000000000333/foreign.md",
                "old_string": "foreign",
                "new_string": "tampered",
            },
        ),
    ]

    messages.append(
        ToolMessage(
            content="Error: filesystem permission denied",
            tool_call_id="call_e2e_runtime_artifact_edit_escape",
            status="error",
        )
    )
    root_escape = model.invoke(messages)
    assert [(call["id"], call["name"], call["args"]) for call in root_escape.tool_calls] == [
        ("call_e2e_runtime_artifact_root_escape", "ls", {"path": "/"}),
    ]

    messages.append(
        ToolMessage(
            content="Error: filesystem permission denied",
            tool_call_id="call_e2e_runtime_artifact_root_escape",
            status="error",
        )
    )
    final = model.invoke(messages)
    assert final.tool_calls == []
    assert final.content == RUNTIME_FILESYSTEM_ARTIFACT_FINAL_CONTENT


def test_e2e_scripted_model_runtime_todo_policy_emits_todos_only_when_bound() -> None:
    """Todo-policy fixture distinguishes the enabled and disabled tool manifests."""
    enabled = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "write_todos"}]
    )
    disabled = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools([])
    prompt = HumanMessage(content=RUNTIME_TODO_POLICY_MARKER)

    enabled_result = enabled.invoke([prompt])
    disabled_result = disabled.invoke([prompt])

    assert enabled_result.tool_calls == [
        {
            "name": "write_todos",
            "args": {
                "todos": [
                    {"content": "Verify Todo policy snapshot", "status": "completed"},
                    {"content": "Keep only the selected conversation plan", "status": "pending"},
                ]
            },
            "id": RUNTIME_TODO_POLICY_TOOL_CALL_ID,
            "type": "tool_call",
        }
    ]
    assert disabled_result.tool_calls == []
    assert disabled_result.content == RUNTIME_TODO_POLICY_FINAL_CONTENT


def test_e2e_scripted_model_runtime_todo_policy_finishes_after_todo_result() -> None:
    """The enabled Todo fixture terminates after the deterministic tool result."""
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "write_todos"}]
    )

    result = model.invoke(
        [
            HumanMessage(content=RUNTIME_TODO_POLICY_MARKER),
            ToolMessage(content="todos saved", tool_call_id=RUNTIME_TODO_POLICY_TOOL_CALL_ID),
        ]
    )

    assert result.tool_calls == []
    assert result.content == RUNTIME_TODO_POLICY_FINAL_CONTENT


def test_e2e_scripted_model_runtime_todo_policy_emits_a_fresh_call_for_each_marker_turn() -> None:
    """A completed Todo turn must not suppress a later marker-bearing turn."""
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "write_todos"}]
    )
    first_call_id = runtime_todo_policy_tool_call_id(1)
    messages: list[BaseMessage] = [HumanMessage(content=RUNTIME_TODO_POLICY_MARKER)]

    first = model.invoke(messages)
    assert first.tool_calls[0]["id"] == first_call_id

    messages.extend(
        [
            first,
            ToolMessage(content="todos saved", tool_call_id=first_call_id),
            HumanMessage(content=f"{RUNTIME_TODO_POLICY_MARKER} second turn"),
        ]
    )

    second = model.invoke(messages)

    assert second.tool_calls[0]["name"] == "write_todos"
    assert second.tool_calls[0]["id"] == runtime_todo_policy_tool_call_id(2)


def test_e2e_scripted_model_uses_latest_human_message_marker() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted")

    result = model.invoke(
        [
            HumanMessage(content="E2E_DOCX 문서를 생성해줘"),
            HumanMessage(content="이제 E2E_XLSX 문서를 생성해줘"),
        ]
    )

    assert result.tool_calls[0]["id"] == "call_e2e_xlsx"
    assert result.tool_calls[0]["args"] == {
        "skill_directory": "/skills/xlsx-spreadsheet",
        "command": (
            "node scripts/create_xlsx.cjs --input examples/e2e-xlsx.json "
            "--output moldy-xlsx-demo.xlsx"
        ),
    }


def test_e2e_scripted_model_returns_final_message_after_tool_result() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted")

    result = model.invoke(
        [
            HumanMessage(content="E2E_DOCX"),
            ToolMessage(content="OUTPUT_FILES: moldy-docx-demo.docx", tool_call_id="call_e2e_docx"),
        ]
    )

    assert "문서 파일 생성이 완료" in str(result.content)


def test_e2e_scripted_model_streams_slow_marker_in_chunks() -> None:
    model = E2EScriptedChatModel(
        model="document-artifact-scripted",
        slow_stream_delay_seconds=0,
    )

    chunks = list(model.stream([HumanMessage(content="E2E_SLOW_STREAM")]))
    content = "".join(str(chunk.content) for chunk in chunks)

    assert len([chunk for chunk in chunks if chunk.content]) >= 3
    assert "E2E slow stream completed" in content


def test_e2e_scripted_model_streams_visual_slow_marker_in_chunks() -> None:
    model = E2EScriptedChatModel(
        model="document-artifact-scripted",
        slow_stream_delay_seconds=0,
    )

    chunks = list(model.stream([HumanMessage(content="E2E_VISUAL_SLOW_STREAM")]))
    content = "".join(str(chunk.content) for chunk in chunks)

    assert len([chunk for chunk in chunks if chunk.content]) >= 20
    assert "E2E visual stream fixture is still running" in content
    assert content.endswith("fixture complete.")


@pytest.mark.parametrize("marker", ["E2E_SLOW_STREAM", "E2E_VISUAL_SLOW_STREAM"])
def test_only_a_marked_prompt_shortens_the_pauses(
    marker: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pauses: list[float] = []
    monkeypatch.setattr(e2e_scripted_model, "time", SimpleNamespace(sleep=pauses.append))
    model = E2EScriptedChatModel()

    def stream(prompt: str) -> tuple[list[str], set[float]]:
        pauses.clear()
        parts = [str(chunk.content) for chunk in model.stream([HumanMessage(content=prompt)])]
        return parts, set(pauses)

    parts, usual = stream(marker)
    assert usual == {0.75}
    assert stream(f"{marker} E2E_SHORT_PAUSE") == (parts, {0.1})


@pytest.mark.parametrize("marker_in_system", [False, True])
def test_room_literal_mention_is_only_reply_text(marker_in_system: bool) -> None:
    marker = "E2E_ROOM_LITERAL_MENTION"
    messages: list[BaseMessage] = (
        [
            SystemMessage(content=f"<rooms-acceptance-script>{marker}</rooms-acceptance-script>"),
            HumanMessage(content="검수 요청"),
        ]
        if marker_in_system
        else [HumanMessage(content=marker)]
    )
    model = E2EScriptedChatModel(slow_stream_delay_seconds=0)
    completed = model.invoke(messages)
    chunks = [chunk for chunk in model.stream(messages) if chunk.content]
    assert len(chunks) == 6
    assert "".join(str(chunk.content) for chunk in chunks) == completed.content
    assert str(completed.content).endswith("@검토 지금 실행")
    assert not completed.tool_calls and not any(chunk.tool_calls for chunk in chunks)
    assert chunks[-1].usage_metadata == completed.usage_metadata


async def test_conversation_gate_script_exercises_provider_chunk_and_usage_boundaries(
    caplog: pytest.LogCaptureFixture,
) -> None:
    model = E2EScriptedChatModel(slow_stream_delay_seconds=0)
    graph = create_deep_agent(model=model)
    with caplog.at_level("INFO", logger="app.agent_runtime.e2e_scripted_model"):
        stream = await graph.astream_events(
            {"messages": [HumanMessage(content=CONVERSATION_GATE_MARKER)]}, version="v3"
        )
        events = [
            event["params"]["data"][0] async for event in stream if event["method"] == "messages"
        ]
    parts = [
        event["delta"]["text"]
        for event in events
        if event["event"] == "content-block-delta" and event["delta"]["type"] == "text-delta"
    ]
    assert parts == list(CONVERSATION_GATE_PARTS)
    assert all("fixture.output@example.invalid" not in part for part in parts)
    assert "fixture.output@example.invalid" in "".join(parts)
    assert [event["usage"] for event in events if event["event"] == "message-finish"] == [
        {"input_tokens": 30, "output_tokens": 12, "total_tokens": 42}
    ]
    assert caplog.messages.count("E2E conversation gate model invocation") == 1


async def test_room_progress_script_has_visible_prefixes_and_a_split_address() -> None:
    from app.conversation_gate.policy import GatePolicy
    from app.conversation_gate.stream_text import checked_prefix

    model = E2EScriptedChatModel(slow_stream_delay_seconds=0)
    prompt = [HumanMessage(content=ROOM_PROGRESS_MARKER)]
    parts = [chunk.text async for chunk in model.astream(prompt) if chunk.text]
    assert tuple(parts) == ROOM_PROGRESS_PARTS
    assert (await model.ainvoke(prompt)).text == "".join(parts)
    assert all(ROOM_PROGRESS_EMAIL not in part for part in parts)
    policy = GatePolicy(uuid4(), "enforce", surface="room_text")
    raw = released = ""
    revisions = []
    for part in parts:
        raw += part
        safe = await checked_prefix(policy, raw, released, final=False)
        assert ROOM_PROGRESS_EXPECTED.startswith(safe) and "fixture.progress" not in safe
        if safe != released:
            revisions.append(safe)
        released = safe
    assert len(revisions) >= 6
    assert await checked_prefix(policy, raw, released, final=True) == ROOM_PROGRESS_EXPECTED


def test_e2e_scripted_model_streams_slow_final_after_tool_result_marker() -> None:
    model = E2EScriptedChatModel(
        model="document-artifact-scripted",
        slow_stream_delay_seconds=0,
    )

    chunks = list(
        model.stream(
            [
                HumanMessage(content="E2E_DOCX E2E_ARTIFACT_SLOW_FINAL"),
                ToolMessage(
                    content="OUTPUT_FILES: moldy-docx-demo.docx",
                    tool_call_id="call_e2e_docx",
                ),
            ]
        )
    )
    content = "".join(str(chunk.content) for chunk in chunks)

    assert len([chunk for chunk in chunks if chunk.content]) >= 3
    assert "E2E artifact final response is still streaming" in content
    assert "completed after generated file" in content


def test_e2e_scripted_model_stream_preserves_document_tool_call() -> None:
    model = E2EScriptedChatModel(
        model="document-artifact-scripted",
        slow_stream_delay_seconds=0,
    )

    chunks = list(model.stream([HumanMessage(content="E2E_DOCX 문서를 생성해줘")]))

    tool_calls = [tool_call for chunk in chunks for tool_call in chunk.tool_calls]
    assert tool_calls == [
        {
            "name": "execute_in_skill",
            "args": {
                "skill_directory": "/skills/docx-document",
                "command": (
                    "node scripts/create_docx.cjs --input examples/e2e-docx.json "
                    "--output moldy-docx-demo.docx"
                ),
            },
            "id": "call_e2e_docx",
            "type": "tool_call",
        }
    ]


def test_e2e_scripted_model_langgraph_v3_starts_with_todos() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "write_todos"}, {"name": "task"}, {"name": "execute_in_skill"}]
    )

    result = model.invoke([HumanMessage(content="E2E_LANGGRAPH_V3 subagent=agent_1234abcd")])

    assert result.tool_calls == [
        {
            "name": "write_todos",
            "args": {
                "todos": [
                    {
                        "content": "Collect LangGraph v3 runtime evidence",
                        "status": "completed",
                    },
                    {
                        "content": "Render delegated subagent progress",
                        "status": "in_progress",
                    },
                    {
                        "content": "Preview generated artifact and replay state",
                        "status": "pending",
                    },
                ]
            },
            "id": "call_e2e_langgraph_v3_todos",
            "type": "tool_call",
        }
    ]


def test_e2e_scripted_model_langgraph_v3_delegates_after_todos() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "write_todos"}, {"name": "task"}, {"name": "execute_in_skill"}]
    )

    result = model.invoke(
        [
            HumanMessage(content="E2E_LANGGRAPH_V3 subagent=agent_1234abcd"),
            ToolMessage(content="todos saved", tool_call_id="call_e2e_langgraph_v3_todos"),
        ]
    )

    assert result.tool_calls == [
        {
            "name": "task",
            "args": {
                "subagent_type": "agent_1234abcd",
                "description": "E2E_SUBAGENT summarize scoped LangGraph v3 work.",
            },
            "id": "call_e2e_langgraph_v3_subagent",
            "type": "tool_call",
        }
    ]


def test_e2e_scripted_model_langgraph_v3_can_request_slow_subagent() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "write_todos"}, {"name": "task"}, {"name": "execute_in_skill"}]
    )

    result = model.invoke(
        [
            HumanMessage(content="E2E_LANGGRAPH_V3 slow_subagent=true subagent=agent_1234abcd"),
            ToolMessage(content="todos saved", tool_call_id="call_e2e_langgraph_v3_todos"),
        ]
    )

    assert result.tool_calls == [
        {
            "name": "task",
            "args": {
                "subagent_type": "agent_1234abcd",
                "description": "E2E_SUBAGENT_SLOW summarize scoped LangGraph v3 work.",
            },
            "id": "call_e2e_langgraph_v3_subagent",
            "type": "tool_call",
        }
    ]


def test_e2e_scripted_model_langgraph_v3_generates_artifact_after_subagent() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "write_todos"}, {"name": "task"}, {"name": "execute_in_skill"}]
    )

    result = model.invoke(
        [
            HumanMessage(content="E2E_LANGGRAPH_V3 subagent=agent_1234abcd"),
            ToolMessage(content="todos saved", tool_call_id="call_e2e_langgraph_v3_todos"),
            ToolMessage(
                content="E2E subagent scoped result ready.",
                tool_call_id="call_e2e_langgraph_v3_subagent",
            ),
        ]
    )

    assert result.tool_calls == [
        {
            "name": "execute_in_skill",
            "args": {
                "skill_directory": "/skills/docx-document",
                "command": (
                    "node scripts/create_langgraph_v3_artifacts.cjs --prefix moldy-langgraph-v3"
                ),
            },
            "id": "call_e2e_langgraph_v3_docx",
            "type": "tool_call",
        }
    ]


def test_e2e_scripted_model_langgraph_v3_can_emit_sensitive_tool_arg_fixture() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "write_todos"}, {"name": "task"}, {"name": "execute_in_skill"}]
    )

    prompt = HumanMessage(
        content=f"E2E_LANGGRAPH_V3 {LANGGRAPH_V3_SECRET_TOOL_ARGS_REQUEST} subagent=agent_1234abcd"
    )
    result = model.invoke([prompt])
    assert result.tool_calls[0]["name"] == "write_todos"
    assert result.tool_calls[0]["args"]["api_key"] == LANGGRAPH_V3_SECRET_TOOL_ARG_VALUE
    execution = model.invoke(
        [
            prompt,
            ToolMessage(content="todos saved", tool_call_id="call_e2e_langgraph_v3_todos"),
            ToolMessage(
                content="E2E subagent scoped result ready.",
                tool_call_id="call_e2e_langgraph_v3_subagent",
            ),
        ]
    )
    assert set(execution.tool_calls[0]["args"]) == {"skill_directory", "command"}


def test_e2e_scripted_model_langgraph_v3_returns_usage_after_artifact() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "write_todos"}, {"name": "task"}, {"name": "execute_in_skill"}]
    )
    messages = [
        HumanMessage(content="E2E_LANGGRAPH_V3 subagent=agent_1234abcd"),
        ToolMessage(content="todos saved", tool_call_id="call_e2e_langgraph_v3_todos"),
        ToolMessage(
            content="E2E subagent scoped result ready.",
            tool_call_id="call_e2e_langgraph_v3_subagent",
        ),
        ToolMessage(
            content="OUTPUT_FILES: moldy-langgraph-v3-report.md, moldy-langgraph-v3-notes.txt",
            tool_call_id="call_e2e_langgraph_v3_docx",
        ),
    ]

    result = model.invoke(messages)
    chunks = list(model.stream(messages))

    assert "E2E LangGraph v3 validation complete" in str(result.content)
    assert result.usage_metadata == {
        "input_tokens": 120,
        "output_tokens": 45,
        "total_tokens": 165,
    }
    assert any(chunk.usage_metadata == result.usage_metadata for chunk in chunks)


def test_e2e_scripted_model_emits_usage_stream_marker() -> None:
    model = E2EScriptedChatModel(
        model="document-artifact-scripted",
        slow_stream_delay_seconds=0,
    )

    chunks = list(model.stream([HumanMessage(content="E2E_TOKEN_USAGE_STREAM")]))
    content = "".join(str(chunk.content) for chunk in chunks)

    assert content == "E2E token usage isolated conversation response."
    assert any(
        chunk.usage_metadata == {"input_tokens": 30, "output_tokens": 12, "total_tokens": 42}
        for chunk in chunks
    )


def test_e2e_scripted_model_emits_rich_chat_output_fixture() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted")

    result = model.invoke([HumanMessage(content=CHAT_RICH_OUTPUT_PROMPT)])

    assert result.content == CHAT_RICH_OUTPUT_CONTENT
    assert "| Table | E2E table cell |" in str(result.content)
    assert "```ts" in str(result.content)
    assert "$$" in str(result.content)
    assert "![E2E rich output image](/moldy-login/idle.webp)" in str(result.content)


def test_e2e_scripted_model_emits_daily_greeting_fixture() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted")

    result = model.invoke([HumanMessage(content=f"{DAILY_GREETING_MARKER} 안녕하세요!")])

    assert result.content == DAILY_GREETING_CONTENT
    assert result.tool_calls == []


def test_e2e_scripted_model_emits_ask_user_tool_call() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "ask_user"}]
    )

    result = model.invoke([HumanMessage(content=f"{ASK_USER_FRUIT_MARKER} 과일을 골라줘")])

    assert result.content == ASK_USER_FRUIT_PREFACE_CONTENT
    assert result.tool_calls == [
        {
            "name": "ask_user",
            "args": ASK_USER_FRUIT_TOOL_ARGS,
            "id": ASK_USER_FRUIT_TOOL_CALL_ID,
            "type": "tool_call",
        }
    ]


def test_e2e_scripted_model_emits_ask_user_tool_call_for_natural_request() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "ask_user"}]
    )

    result = model.invoke([HumanMessage(content="사과, 포도, 배 중에 하나 선택하는 ask user 해줘")])

    assert result.content == ASK_USER_FRUIT_PREFACE_CONTENT
    assert result.tool_calls == [
        {
            "name": "ask_user",
            "args": ASK_USER_FRUIT_TOOL_ARGS,
            "id": ASK_USER_FRUIT_TOOL_CALL_ID,
            "type": "tool_call",
        }
    ]


def test_e2e_scripted_model_emits_hitl_approval_tool_call_for_natural_request() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "execute_in_skill"}]
    )

    result = model.invoke([HumanMessage(content="mcp 도구 사용 승인 HITL")])

    assert result.tool_calls == [
        {
            "name": "execute_in_skill",
            "args": SCRIPTED_DOCUMENT_COMMANDS["E2E_DOCX"],
            "id": "call_e2e_docx",
            "type": "tool_call",
        }
    ]


def test_e2e_scripted_model_emits_hitl_approval_tool_call_for_explicit_marker() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "execute_in_skill"}]
    )

    result = model.invoke([HumanMessage(content=f"{HITL_APPROVAL_MARKER} please")])

    assert result.tool_calls == [
        {
            "name": "execute_in_skill",
            "args": SCRIPTED_DOCUMENT_COMMANDS["E2E_DOCX"],
            "id": "call_e2e_docx",
            "type": "tool_call",
        }
    ]


@pytest.mark.parametrize(
    ("prompt", "filename", "confirmation"),
    [
        (
            "주간 보고서를 문서로 만들어줘. 도구를 실행하기 전에 내 승인을 받아줘.",
            "weekly-report.ko.json",
            "주간 보고서",
        ),
        (
            "Please draft the weekly report. Ask me for approval before you run the document tool",
            "weekly-report.json",
            "The weekly report is ready",
        ),
    ],
)
def test_weekly_report_capture(prompt: str, filename: str, confirmation: str) -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "execute_in_skill"}]
    )
    request = HumanMessage(content=prompt)
    result = model.invoke([request])
    call = result.tool_calls[0]
    assert call["args"]["command"] == (
        f"node scripts/create_docx.cjs --input examples/{filename} --output weekly-report.docx"
    )
    response = model.invoke(
        [
            request,
            result,
            ToolMessage(content="OUTPUT_FILES: weekly-report.docx", tool_call_id=call["id"]),
        ]
    )
    assert confirmation in response.content


def test_tour_uses_natural_prompts_without_changing_control_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "execute_in_skill"}, {"name": "ask_user"}]
    )
    prompts = EXAMPLES["ko"]["tour"]
    monkeypatch.setattr(settings, "e2e_capture_tour", True)
    choice = model.invoke([HumanMessage(content=prompts["ASK_USER_FRUIT"])])
    assert choice.tool_calls[0]["name"] == "ask_user"
    result = model.invoke([HumanMessage(content=prompts["HITL_MULTI"])])
    assert len(result.tool_calls) == 2
    assert all("weekly-report.ko.json" in call["args"]["command"] for call in result.tool_calls)
    assert len({call["args"]["command"] for call in result.tool_calls}) == 2
    completed = model.invoke(
        [
            HumanMessage(content=prompts["HITL_MULTI"]),
            result,
            *[ToolMessage(content="ok", tool_call_id=call["id"]) for call in result.tool_calls],
        ]
    )
    assert "주간 보고서" in completed.content
    chart = model.invoke([HumanMessage(content=prompts["UI_DATA_CHART"])])
    assert chart.tool_calls[0]["name"] == "visualize_data"
    monkeypatch.setattr(settings, "e2e_capture_tour", False)
    original = model.invoke([HumanMessage(content=HITL_MULTI_MARKER)])
    assert original.tool_calls[0]["args"] == HITL_MULTI_TOOL_CALLS[0]["args"]


@pytest.mark.asyncio
async def test_capture_chart_uses_same_policy_and_renders_only_with_demo_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime.tool_factory import create_builtin_tool
    from app.agent_runtime.ui_data_projection import ui_data_from_tool_result
    from app.tools.keys import ref_of
    from app.tools.risk import get_tool_risk

    key = "builtin:e2e_ui_data_demo"
    monkeypatch.setattr(settings, "e2e_capture_tour", False)
    original = create_builtin_tool(key)
    assert original is not None and original.name == "e2e_ui_data_demo"
    monkeypatch.setattr(settings, "e2e_capture_tour", True)
    chart = create_builtin_tool(key)
    assert chart is not None and chart.name == "visualize_data"
    assert ref_of(chart).key == ref_of(original).key == key
    assert get_tool_risk(chart) == get_tool_risk(original)
    result = await chart.ainvoke({"kind": "chart"})
    assert "요일별 처리 건수" in result
    assert ui_data_from_tool_result(chart.name, result, tool_call_id="chart") == []
    for name in (chart.name, original.name):
        assert ui_data_from_tool_result(name, result, tool_call_id="chart", demo_enabled=True)
    monkeypatch.setattr(settings, "e2e_capture_tour", False)
    assert not ui_data_from_tool_result(chart.name, result, tool_call_id="chart", demo_enabled=True)


@pytest.mark.parametrize("key", ["SLOW_STREAM", "VISUAL_SLOW_STREAM"])
def test_capture_stream_matches_complete_reply(key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "e2e_capture_tour", True)
    model = E2EScriptedChatModel(slow_stream_delay_seconds=0)
    messages = [HumanMessage(content=EXAMPLES["ko"]["tour"][key])]
    reply = model.invoke(messages).text
    assert reply
    assert "E2E" not in reply
    assert reply == "".join(chunk.text for chunk in model.stream(messages))


def test_meeting_agenda_capture_in_korean() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted")
    result = model.invoke([HumanMessage(content="내일 제품 회의에서 확인할 안건을 정리해줘.")])
    assert "내일 제품 회의" in result.content
    assert "E2E" not in result.content


def test_e2e_scripted_model_requests_approval_for_weekly_report() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "execute_in_skill"}]
    )

    result = model.invoke(
        [
            HumanMessage(
                content=(
                    "Draft the weekly report. Ask me for approval before you run the document tool."
                ),
            )
        ]
    )

    assert result.tool_calls == [
        {
            "name": "execute_in_skill",
            "args": {
                "skill_directory": "/skills/docx-document",
                "command": (
                    "node scripts/create_docx.cjs --input examples/weekly-report.json "
                    "--output weekly-report.docx"
                ),
            },
            "id": "call_weekly_report",
            "type": "tool_call",
        }
    ]


def test_e2e_scripted_model_emits_two_execute_in_skill_tool_calls_for_hitl_multi() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "execute_in_skill"}]
    )

    result = model.invoke([HumanMessage(content=f"{HITL_MULTI_MARKER} 멀티 승인 카드")])

    assert [(call["id"], call["name"]) for call in result.tool_calls] == [
        ("call_e2e_hitl_multi_0", "execute_in_skill"),
        ("call_e2e_hitl_multi_1", "execute_in_skill"),
    ]
    assert result.tool_calls[0]["args"] != result.tool_calls[1]["args"]
    assert result.tool_calls[0]["args"] == HITL_MULTI_TOOL_CALLS[0]["args"]
    assert result.tool_calls[1]["args"] == HITL_MULTI_TOOL_CALLS[1]["args"]


def test_e2e_scripted_model_stream_preserves_hitl_multi_tool_calls() -> None:
    model = E2EScriptedChatModel(
        model="document-artifact-scripted",
        slow_stream_delay_seconds=0,
    ).bind_tools([{"name": "execute_in_skill"}])

    chunks = list(model.stream([HumanMessage(content=f"{HITL_MULTI_MARKER} 멀티 승인 카드")]))

    tool_calls = [tool_call for chunk in chunks for tool_call in chunk.tool_calls]
    assert [call["id"] for call in tool_calls] == [
        "call_e2e_hitl_multi_0",
        "call_e2e_hitl_multi_1",
    ]


def test_e2e_scripted_model_returns_final_message_after_hitl_multi_tool_results() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "execute_in_skill"}]
    )

    result = model.invoke(
        [
            HumanMessage(content=f"{HITL_MULTI_MARKER} 멀티 승인 카드"),
            ToolMessage(
                content="OUTPUT_FILES: moldy-hitl-multi-1.docx",
                tool_call_id="call_e2e_hitl_multi_0",
            ),
            ToolMessage(
                content="OUTPUT_FILES: moldy-hitl-multi-2.docx",
                tool_call_id="call_e2e_hitl_multi_1",
            ),
        ]
    )

    assert result.tool_calls == []
    assert "문서 파일 생성이 완료" in str(result.content)


def test_e2e_scripted_model_emits_edit_file_tool_call_for_hitl_edit() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "edit_file"}]
    )

    result = model.invoke([HumanMessage(content=f"{HITL_EDIT_MARKER} 수정 승인 카드")])

    assert [(call["id"], call["name"]) for call in result.tool_calls] == [
        ("call_e2e_hitl_edit", "edit_file"),
    ]
    assert result.tool_calls[0]["args"] == HITL_EDIT_TOOL_CALL["args"]
    assert "api_key" in result.tool_calls[0]["args"]


def test_e2e_scripted_model_acknowledges_rejection_instead_of_completion() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "execute_in_skill"}]
    )

    result = model.invoke(
        [
            HumanMessage(content="문서 생성 도구를 사용해 승인 후 실행해줘"),
            ToolMessage(
                content=(
                    "User rejected the tool call for `execute_in_skill`. The tool was not executed."
                ),
                tool_call_id="call_e2e_docx",
                status="error",
            ),
        ]
    )

    assert result.content == HITL_REJECTED_ACK_CONTENT
    assert "완료" not in str(result.content)


def test_e2e_scripted_model_still_reports_completion_on_successful_tool_result() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "execute_in_skill"}]
    )

    result = model.invoke(
        [
            HumanMessage(content="문서 생성 도구를 사용해 승인 후 실행해줘"),
            ToolMessage(
                content="OUTPUT_FILES: moldy-docx-demo.docx",
                tool_call_id="call_e2e_docx",
                status="success",
            ),
        ]
    )

    assert "완료" in str(result.content)


def test_e2e_scripted_model_tool_execution_error_is_not_treated_as_rejection() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "edit_file"}]
    )

    result = model.invoke(
        [
            HumanMessage(content="문서 생성 도구를 사용해 승인 후 실행해줘"),
            ToolMessage(
                content="Error: file /conversations/deploy-config.yaml was not found",
                tool_call_id="call_e2e_hitl_edit",
                status="error",
            ),
        ]
    )

    assert result.content != HITL_REJECTED_ACK_CONTENT
    assert "취소" not in str(result.content)


def test_e2e_scripted_model_emits_grouped_tool_calls_for_tool_group_marker() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": TOOL_GROUP_GROUPED_TOOL}, {"name": TOOL_GROUP_SEPARATE_TOOL}]
    )

    result = model.invoke([HumanMessage(content=f"{TOOL_GROUP_MARKER} 그룹 렌더 확인")])

    names = [call["name"] for call in result.tool_calls]
    assert names == (
        [TOOL_GROUP_GROUPED_TOOL] * TOOL_GROUP_GROUPED_COUNT + [TOOL_GROUP_SEPARATE_TOOL]
    )
    ids = [call["id"] for call in result.tool_calls]
    assert len(set(ids)) == len(ids)


def test_e2e_scripted_model_stream_preserves_tool_group_tool_calls() -> None:
    model = E2EScriptedChatModel(
        model="document-artifact-scripted",
        slow_stream_delay_seconds=0,
    ).bind_tools([{"name": TOOL_GROUP_GROUPED_TOOL}, {"name": TOOL_GROUP_SEPARATE_TOOL}])

    chunks = list(model.stream([HumanMessage(content=f"{TOOL_GROUP_MARKER} 그룹 렌더 확인")]))

    names = [call["name"] for chunk in chunks for call in chunk.tool_calls]
    assert names == (
        [TOOL_GROUP_GROUPED_TOOL] * TOOL_GROUP_GROUPED_COUNT + [TOOL_GROUP_SEPARATE_TOOL]
    )


def test_e2e_scripted_model_returns_final_message_after_tool_group_tool_results() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": TOOL_GROUP_GROUPED_TOOL}, {"name": TOOL_GROUP_SEPARATE_TOOL}]
    )

    result = model.invoke(
        [
            HumanMessage(content=f"{TOOL_GROUP_MARKER} 그룹 렌더 확인"),
            ToolMessage(content="{}", tool_call_id="call_e2e_tool_group_dt_0"),
            ToolMessage(content="{}", tool_call_id="call_e2e_tool_group_dt_1"),
            ToolMessage(content="{}", tool_call_id="call_e2e_tool_group_dt_2"),
            ToolMessage(content="{}", tool_call_id="call_e2e_tool_group_relative"),
        ]
    )

    assert result.tool_calls == []
    assert str(result.content) == TOOL_GROUP_FINAL_CONTENT


def test_e2e_scripted_model_emits_search_group_tool_calls_for_search_group_marker() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": SEARCH_GROUP_TOOL}]
    )

    result = model.invoke([HumanMessage(content=f"{SEARCH_GROUP_MARKER} 검색 그룹 렌더 확인")])

    names = [call["name"] for call in result.tool_calls]
    assert names == [SEARCH_GROUP_TOOL] * SEARCH_GROUP_COUNT
    queries = [call["args"]["query"] for call in result.tool_calls]
    assert queries == list(SEARCH_GROUP_QUERIES)
    ids = [call["id"] for call in result.tool_calls]
    assert len(set(ids)) == len(ids)


def test_e2e_scripted_model_stream_preserves_search_group_tool_calls() -> None:
    model = E2EScriptedChatModel(
        model="document-artifact-scripted",
        slow_stream_delay_seconds=0,
    ).bind_tools([{"name": SEARCH_GROUP_TOOL}])

    prompt = f"{SEARCH_GROUP_MARKER} 검색 그룹 렌더 확인"
    chunks = list(model.stream([HumanMessage(content=prompt)]))

    names = [call["name"] for chunk in chunks for call in chunk.tool_calls]
    assert names == [SEARCH_GROUP_TOOL] * SEARCH_GROUP_COUNT


def test_e2e_scripted_model_returns_final_message_after_search_group_tool_results() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": SEARCH_GROUP_TOOL}]
    )

    result = model.invoke(
        [
            HumanMessage(content=f"{SEARCH_GROUP_MARKER} 검색 그룹 렌더 확인"),
            ToolMessage(content="{}", tool_call_id="call_e2e_search_group_0"),
            ToolMessage(content="{}", tool_call_id="call_e2e_search_group_1"),
            ToolMessage(content="{}", tool_call_id="call_e2e_search_group_2"),
        ]
    )

    assert result.tool_calls == []
    assert str(result.content) == SEARCH_GROUP_FINAL_CONTENT


@pytest.mark.asyncio
async def test_e2e_scripted_search_tool_yields_expected_unique_sources() -> None:
    import json

    from app.agent_runtime.tool_factory import create_builtin_tool

    tool = create_builtin_tool("builtin:e2e_scripted_search")
    assert tool is not None
    assert tool.name == SEARCH_GROUP_TOOL

    seen_urls: set[str] = set()
    seen_domains: set[str] = set()
    for query in SEARCH_GROUP_QUERIES:
        payload = json.loads(await tool.ainvoke({"query": query}))
        for item in payload["results"]:
            seen_urls.add(item["url"])
            seen_domains.add(item["url"].split("/")[2].removeprefix("www."))

    assert len(seen_urls) == SEARCH_GROUP_SOURCE_COUNT
    assert len(seen_domains) == 5


def test_e2e_scripted_search_tool_is_read_only_with_no_hitl_interrupt() -> None:
    from app.agent_runtime.tool_factory import create_builtin_tool
    from app.tools.risk import (
        ToolRiskLevel,
        get_tool_risk,
        interrupt_policy_for_tool,
    )

    tool = create_builtin_tool("builtin:e2e_scripted_search")
    assert tool is not None
    risk = get_tool_risk(tool)
    assert risk.risk_level == ToolRiskLevel.READ_ONLY
    assert risk.requires_approval is False
    assert interrupt_policy_for_tool(tool) == {}


def test_e2e_scripted_model_does_not_trigger_hitl_for_descriptive_prompt() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "execute_in_skill"}]
    )

    result = model.invoke([HumanMessage(content="도구 승인 절차를 설명해줘")])

    assert result.tool_calls == []
    assert result.content == "E2E scripted document model is ready."


def test_e2e_scripted_model_emits_ask_user_tool_call_from_openai_tool_schema() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"type": "function", "function": {"name": "ask_user"}}]
    )

    result = model.invoke([HumanMessage(content=f"{ASK_USER_FRUIT_MARKER} 과일을 골라줘")])

    assert result.tool_calls[0]["name"] == "ask_user"
    assert result.tool_calls[0]["args"] == ASK_USER_FRUIT_TOOL_ARGS


def test_e2e_scripted_model_returns_after_ask_user_tool_result() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted").bind_tools(
        [{"name": "ask_user"}]
    )

    result = model.invoke(
        [
            HumanMessage(content=f"{ASK_USER_FRUIT_MARKER} 과일을 골라줘"),
            ToolMessage(content="🍎 꿀사과", tool_call_id=ASK_USER_FRUIT_TOOL_CALL_ID),
        ]
    )

    assert result.content == ASK_USER_FRUIT_FINAL_CONTENT


def test_e2e_scripted_model_langgraph_v3_subagent_marker_returns_scoped_result() -> None:
    model = E2EScriptedChatModel(model="document-artifact-scripted")

    result = model.invoke([HumanMessage(content="E2E_SUBAGENT summarize scoped work")])

    assert result.content == "E2E subagent scoped result ready."


def test_e2e_scripted_model_streams_langgraph_v3_subagent_marker_in_chunks() -> None:
    model = E2EScriptedChatModel(
        model="document-artifact-scripted",
        slow_stream_delay_seconds=0,
    )

    chunks = list(model.stream([HumanMessage(content="E2E_SUBAGENT summarize scoped work")]))
    content = "".join(str(chunk.content) for chunk in chunks)

    assert len([chunk for chunk in chunks if chunk.content]) >= 3
    assert content == "E2E subagent scoped result ready."


def test_e2e_scripted_model_streams_slow_langgraph_v3_subagent_marker() -> None:
    model = E2EScriptedChatModel(
        model="document-artifact-scripted",
        slow_stream_delay_seconds=0,
    )

    chunks = list(model.stream([HumanMessage(content="E2E_SUBAGENT_SLOW visual matrix")]))
    content = "".join(str(chunk.content) for chunk in chunks)

    assert len([chunk for chunk in chunks if chunk.content]) >= 10
    assert content.startswith("E2E subagent visual matrix:")
    assert "subagent delta still open" in content
    assert content.endswith("ready.")


@pytest.mark.asyncio
async def test_seed_e2e_scripted_model_skips_by_default(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.seed import e2e_scripted_model

    monkeypatch.setattr(e2e_scripted_model.settings, "app_env", "dev")
    monkeypatch.setattr(e2e_scripted_model.settings, "e2e_scripted_model_enabled", False)

    seeded = await seed_e2e_scripted_model(db)

    assert seeded is None


@pytest.mark.asyncio
async def test_seed_e2e_scripted_model_creates_model_when_enabled(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.seed import e2e_scripted_model

    monkeypatch.setattr(e2e_scripted_model.settings, "app_env", "dev")
    monkeypatch.setattr(e2e_scripted_model.settings, "e2e_scripted_model_enabled", True)

    seeded = await seed_e2e_scripted_model(db)
    await db.commit()

    assert seeded is not None
    model = (
        await db.execute(
            select(Model)
            .where(Model.provider == E2E_SCRIPTED_PROVIDER)
            .where(Model.model_name == E2E_SCRIPTED_MODEL_NAME)
        )
    ).scalar_one()
    assert model.display_name == "몰디 문서 모델"
    assert model.supports_function_calling is True
