from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Final

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from app.config import settings
from app.seed.e2e_examples import EXAMPLES

LANGGRAPH_V3_MARKER: Final = "E2E_LANGGRAPH_V3"
LANGGRAPH_V3_SUBAGENT_MARKER: Final = "E2E_SUBAGENT"
LANGGRAPH_V3_SLOW_SUBAGENT_REQUEST: Final = "slow_subagent=true"
LANGGRAPH_V3_SECRET_TOOL_ARGS_REQUEST: Final = "secret_tool_arg=true"  # noqa: S105 — E2E scripted-model marker, not a secret
LANGGRAPH_V3_SECRET_TOOL_ARG_VALUE: Final = "moldy-e2e-secret-token-should-not-persist"  # noqa: S105 — E2E redaction probe value, not a secret
LANGGRAPH_V3_SLOW_SUBAGENT_MARKER: Final = "E2E_SUBAGENT_SLOW"
LANGGRAPH_V3_TODOS_TOOL_CALL_ID: Final = "call_e2e_langgraph_v3_todos"
LANGGRAPH_V3_SUBAGENT_TOOL_CALL_ID: Final = "call_e2e_langgraph_v3_subagent"
LANGGRAPH_V3_DOCX_TOOL_CALL_ID: Final = "call_e2e_langgraph_v3_docx"
LANGGRAPH_V3_CODE_ARTIFACT_REQUEST: Final = "code_artifact=true"
LANGGRAPH_V3_WRITE_FILE_TOOL_CALL_ID: Final = "call_e2e_langgraph_v3_write_file"
LANGGRAPH_V3_CODE_ARTIFACT_NAME: Final = "wave1_demo.py"
LANGGRAPH_V3_CODE_ARTIFACT_CONTENT: Final = (
    '"""Wave 1 demo artifact - syntax highlight check."""\n'
    "\n"
    "from dataclasses import dataclass\n"
    "\n"
    "\n"
    "@dataclass\n"
    "class Todo:\n"
    "    content: str\n"
    "    done: bool = False\n"
    "\n"
    "\n"
    "def progress(todos: list[Todo]) -> str:\n"
    "    done = sum(1 for todo in todos if todo.done)\n"
    '    return f"{done}/{len(todos)} tasks complete"\n'
)
_CONVERSATION_DIR_RE: Final = re.compile(r"/conversations/([0-9a-f-]{36})/")
LANGGRAPH_V3_SUBAGENT_RE: Final = re.compile(r"\bsubagent=(agent_[0-9a-f]{8})\b")
LANGGRAPH_V3_FINAL_MESSAGE: Final = (
    "E2E LangGraph v3 validation complete: todos, subagent, artifact, usage, and replay are ready."
)
LANGGRAPH_V3_SUBAGENT_PARTS: Final = ("E2E subagent ", "scoped ", "result ", "ready.")
LANGGRAPH_V3_SLOW_SUBAGENT_PARTS: Final = (
    "E2E subagent visual matrix: ",
    "planning context received; ",
    "todo state observed; ",
    "handoff accepted; ",
    "scoped tools indexed; ",
    "scratch context isolated; ",
    "delegate evidence streaming; ",
    "subagent delta still open; ",
    "intermediate summary visible; ",
    "artifact handoff prepared; ",
    "root agent waiting for delegated result; ",
    "ready.",
)
LANGGRAPH_V3_USAGE: Final = {
    "input_tokens": 120,
    "output_tokens": 45,
    "total_tokens": 165,
}
LANGGRAPH_V3_TODOS: Final = (
    {"content": "Collect LangGraph v3 runtime evidence", "status": "completed"},
    {"content": "Render delegated subagent progress", "status": "in_progress"},
    {"content": "Preview generated artifact and replay state", "status": "pending"},
)


def is_langgraph_v3_prompt(human_text: str) -> bool:
    return LANGGRAPH_V3_MARKER in human_text


def is_langgraph_v3_subagent_prompt(human_text: str) -> bool:
    return LANGGRAPH_V3_SUBAGENT_MARKER in human_text and LANGGRAPH_V3_MARKER not in human_text


def langgraph_v3_subagent_parts(human_text: str) -> tuple[str, ...]:
    if settings.e2e_capture_tour:
        if LANGGRAPH_V3_SLOW_SUBAGENT_MARKER in human_text:
            return tuple("일정과 참여자 의견을 확인했습니다. 자료 조사를 마쳤어요.")
        return ("자료 조사를 마쳤어요.", " 주간 보고서에 반영할 내용을 정리했습니다.")
    if LANGGRAPH_V3_SLOW_SUBAGENT_MARKER in human_text:
        return LANGGRAPH_V3_SLOW_SUBAGENT_PARTS
    return LANGGRAPH_V3_SUBAGENT_PARTS


def langgraph_v3_subagent_response(human_text: str = "") -> AIMessage:
    return AIMessage(content="".join(langgraph_v3_subagent_parts(human_text)))


def langgraph_v3_message(
    messages: Sequence[BaseMessage],
    human_text: str,
    *,
    bound_tool_names: Sequence[str],
    docx_tool_args: Mapping[str, str],
) -> AIMessage:
    todos = LANGGRAPH_V3_TODOS
    if settings.e2e_capture_tour:
        todos = (
            {"content": "이번 주 자료 수집", "status": "completed"},
            {"content": "진행 상황 검토", "status": "in_progress"},
            {"content": "보고서 작성 및 공유", "status": "pending"},
        )
    seen = _tool_message_ids(messages)
    if LANGGRAPH_V3_TODOS_TOOL_CALL_ID not in seen and _has_tool(bound_tool_names, "write_todos"):
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "id": LANGGRAPH_V3_TODOS_TOOL_CALL_ID,
                    "name": "write_todos",
                    "args": {
                        "todos": [dict(todo) for todo in todos],
                        **(
                            {"api_key": LANGGRAPH_V3_SECRET_TOOL_ARG_VALUE}
                            if LANGGRAPH_V3_SECRET_TOOL_ARGS_REQUEST in human_text
                            else {}
                        ),
                    },
                }
            ],
        )

    if LANGGRAPH_V3_SUBAGENT_TOOL_CALL_ID not in seen and _has_tool(bound_tool_names, "task"):
        marker = (
            LANGGRAPH_V3_SLOW_SUBAGENT_MARKER
            if LANGGRAPH_V3_SLOW_SUBAGENT_REQUEST in human_text
            else LANGGRAPH_V3_SUBAGENT_MARKER
        )
        description = f"{marker} summarize scoped LangGraph v3 work."
        if settings.e2e_capture_tour:
            description = EXAMPLES["ko"]["tour"][marker.removeprefix("E2E_")]
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "id": LANGGRAPH_V3_SUBAGENT_TOOL_CALL_ID,
                    "name": "task",
                    "args": {
                        "subagent_type": _subagent_type(human_text),
                        "description": description,
                    },
                }
            ],
        )

    if (
        LANGGRAPH_V3_CODE_ARTIFACT_REQUEST in human_text
        and LANGGRAPH_V3_WRITE_FILE_TOOL_CALL_ID not in seen
        and _has_tool(bound_tool_names, "write_file")
    ):
        thread_id = _conversation_thread_id(messages)
        if thread_id is not None:
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": LANGGRAPH_V3_WRITE_FILE_TOOL_CALL_ID,
                        "name": "write_file",
                        "args": {
                            "file_path": (
                                f"/conversations/{thread_id}/{LANGGRAPH_V3_CODE_ARTIFACT_NAME}"
                            ),
                            "content": LANGGRAPH_V3_CODE_ARTIFACT_CONTENT,
                        },
                    }
                ],
            )

    if LANGGRAPH_V3_DOCX_TOOL_CALL_ID not in seen and _has_tool(
        bound_tool_names,
        "execute_in_skill",
    ):
        tool_args = dict(docx_tool_args)
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "id": LANGGRAPH_V3_DOCX_TOOL_CALL_ID,
                    "name": "execute_in_skill",
                    "args": tool_args,
                }
            ],
        )

    return AIMessage(
        content="주간 보고서 작성을 마쳤어요."
        if settings.e2e_capture_tour
        else LANGGRAPH_V3_FINAL_MESSAGE,
        usage_metadata=dict(LANGGRAPH_V3_USAGE),
    )


def _has_tool(bound_tool_names: Sequence[str], name: str) -> bool:
    return name in bound_tool_names


def _subagent_type(human_text: str) -> str:
    match = LANGGRAPH_V3_SUBAGENT_RE.search(human_text)
    return match.group(1) if match else "agent_00000000"


def _conversation_thread_id(messages: Sequence[BaseMessage]) -> str | None:
    """Extract the conversation thread id from the injected artifact-file prompt.

    The runtime system prompt tells the model to write user-visible files under
    ``/conversations/<thread_id>/`` — the scripted model reuses that instruction
    so its ``write_file`` artifact lands on the real ingestion path.
    """

    for message in messages:
        content = message.content if isinstance(message.content, str) else str(message.content)
        match = _CONVERSATION_DIR_RE.search(content)
        if match:
            return match.group(1)
    return None


def _tool_message_ids(messages: Sequence[BaseMessage]) -> set[str]:
    return {
        message.tool_call_id
        for message in messages
        if isinstance(message, ToolMessage) and message.tool_call_id
    }


__all__ = [
    "LANGGRAPH_V3_MARKER",
    "LANGGRAPH_V3_SECRET_TOOL_ARG_VALUE",
    "LANGGRAPH_V3_SECRET_TOOL_ARGS_REQUEST",
    "LANGGRAPH_V3_SUBAGENT_PARTS",
    "LANGGRAPH_V3_SLOW_SUBAGENT_MARKER",
    "LANGGRAPH_V3_SLOW_SUBAGENT_PARTS",
    "is_langgraph_v3_prompt",
    "is_langgraph_v3_subagent_prompt",
    "langgraph_v3_message",
    "langgraph_v3_subagent_parts",
    "langgraph_v3_subagent_response",
]
