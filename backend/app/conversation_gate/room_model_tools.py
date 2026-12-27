"""Select checked Room tools by the actual executable installed in this root graph."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.tools import BaseTool

from app.agent_runtime.message_ids import is_auto_message_id
from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text, is_private_egress_identifier
from app.conversation_gate.policy import Direction, GatePolicy
from app.conversation_gate.room_news_fields import (
    ROOM_NEWS_TOOL,
    checked_room_news_call,
    checked_room_news_result,
    room_news_query,
)
from app.conversation_gate.room_peer_fields import ROOM_PEER_TOOL, checked_peer_call, peer_arguments
from app.conversation_gate.room_plan import (
    ROOM_PLAN_COMPLETED,
    ROOM_PLAN_SAVED,
    ROOM_PLAN_TOOL,
    checked_plan_call,
    plan_args,
    room_write_todos,
    valid_plan_receipt,
)
from app.conversation_gate.room_question_fields import (
    checked_room_question_call,
    room_question_runtime_enabled,
    room_question_texts,
)
from app.conversation_gate.stream_text import checked_message_text
from app.conversation_runs.room_controls import ROOM_CONTROL_VERSION, supports_room_controls

ROOM_QUESTION_GUIDANCE = (
    "## Room replies\n"
    "Plain text closes this assignment. The requester sees only the finished answer. When asked "
    "to check with the requester, confirm or let them choose, call the `ask_user` tool first. "
    "Also use it if an essential fact is missing. Send one clear question in `question`. Omit "
    "`options` for free replies. Wait for their response and use it to finish the task. Never "
    "ask whether more help is needed. Use only tools offered in this turn.\n"
    "If the facts suffice, deliver the result directly. Omit excluded details and explanations "
    "of omissions. Verify quantities against units and separate identifiers from amounts. Keep "
    "qualifications inside the requested length. No editorial notes, promises, new deadlines or "
    "selection rules.\n"
    "독자가 읽을 글은 제공된 사실만으로 작성하세요. 직접 정하지 않은 조건을 추가하거나, 인원 "
    "제한만 보고 선착순 같은 선발 방식을 가정하지 마세요. 제외한 항목은 추정이나 추후 안내로 "
    "언급하지 말고, 생략했다는 말이나 각주도 남기지 마세요. 별도 지시가 없으면 제목은 주제만 "
    "짧게 쓰고, 세부 조건은 본문에 한 번씩만 넣으세요. 제목을 제외한 본문에서 문장마다 다른 "
    "정보를 전하고 요청자가 지정한 줄 수와 문장 수를 지켜 주세요.\n"
    "수량 계산은 요청 문장에 붙은 단위로 검산하세요. 예를 들어 '주문번호 A번, B상자, 상자당 C원'"
    "이면 B와 C만 곱하세요. 구입한 물건의 수량과 단가가 각각 명시됐다면 연도, 상품명에 붙은 "
    "숫자, 기수나 일련번호는 계산에서 빼세요. 총액만 요청받으면 계산 과정은 적지 마세요."
)


def allowed_room_tools(
    policy: GatePolicy, room: RoomExecutionContext | None, tools: Sequence[object]
) -> list[BaseTool]:
    if (
        room is None
        or not supports_room_controls(room.control_version)
        or not room_question_runtime_enabled(policy)
    ):
        return []
    from app.agent_runtime.tools.room_question import (
        room_ask_user,
        room_ask_user_with_multiple_choices,
    )

    extended = room.control_version == ROOM_CONTROL_VERSION
    result: list[BaseTool] = []
    for tool in tools:
        if not isinstance(tool, BaseTool):
            continue
        if tool is room_ask_user or (
            extended and (tool is room_ask_user_with_multiple_choices or tool is room_write_todos)
        ):
            result.append(tool)
        elif tool.name == "current_datetime":
            from app.agent_runtime.room_clock_approval import is_room_clock_tool

            if is_room_clock_tool(tool):
                result.append(tool)
        elif tool.name == ROOM_PEER_TOOL:
            from app.agent_runtime.room_peer_tool import RoomPeerTool

            if type(tool) is RoomPeerTool and tool.matches(room, policy):
                result.append(tool)
        elif tool.name == ROOM_NEWS_TOOL:
            from app.agent_runtime.room_news_connection import is_room_news_tool

            if is_room_news_tool(tool, room=room, policy=policy):
                result.append(tool)
    return result


def require_offered_call(message: AIMessage, names: set[str]) -> None:
    if len(message.tool_calls) != 1 or message.tool_calls[0]["name"] not in names:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)


def room_call_text_fields(call: Mapping[str, Any]) -> list[str]:
    if call.get("name") == ROOM_PLAN_TOOL:
        return [item.content for item in plan_args(call.get("args"))]
    if call.get("name") == ROOM_PEER_TOOL:
        return [peer_arguments(call.get("args"))[1]]
    if call.get("name") == "ask_user":
        return room_question_texts(call.get("args"))
    if call.get("name") == ROOM_NEWS_TOOL:
        return [room_news_query(call.get("args"))]
    if call.get("name") == "current_datetime":
        return []
    raise GateRejected(GateReason.UNSUPPORTED_FIELD)


def room_history_tool_texts(messages: Sequence[BaseMessage], names: set[str]) -> list[str]:
    """Only completed calls from this graph's tools can form another provider request."""
    texts: list[str] = []
    pending: tuple[str, str] | None = None
    pending_args: object = None
    for message in messages:
        if isinstance(message, ToolMessage):
            if pending is None or pending != (message.name, message.tool_call_id):
                raise GateRejected(GateReason.INVALID_ADMISSION)
            if message.name == ROOM_PLAN_TOOL and not valid_plan_receipt(
                message.content, plan_args(pending_args)
            ):
                raise GateRejected(GateReason.INVALID_ADMISSION)
            pending = None
            pending_args = None
        elif pending is not None:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        elif isinstance(message, AIMessage) and message.tool_calls:
            require_offered_call(message, names)
            [call] = message.tool_calls
            if not isinstance(call["id"], str):
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            pending = (call["name"], call["id"])
            pending_args = call["args"]
            texts.extend(room_call_text_fields(call))
    if pending is not None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return texts


async def checked_room_call(
    policy: GatePolicy, call: dict[str, Any], *, direction: Direction
) -> dict[str, Any]:
    if call.get("name") == ROOM_PLAN_TOOL:
        return await checked_plan_call(policy, call, direction=direction)
    if call.get("name") == ROOM_PEER_TOOL:
        return await checked_peer_call(policy, call, direction=direction)
    if call.get("name") == ROOM_NEWS_TOOL:
        return await checked_room_news_call(policy, call, direction=direction)
    if call.get("name") == "current_datetime":
        from app.conversation_gate.room_approval_checkpoint import checked_room_clock_call

        return await checked_room_clock_call(policy, call, direction=direction)
    return await checked_room_question_call(policy, call, direction=direction)


async def checked_room_tool_message(
    policy: GatePolicy, message: ToolMessage, *, direction: Direction
) -> ToolMessage:
    if (
        not room_question_runtime_enabled(policy)
        or type(message.content) is not str
        or (message.artifact is not None and message.name != ROOM_NEWS_TOOL)
        or message.name
        not in ("ask_user", "current_datetime", ROOM_NEWS_TOOL, ROOM_PEER_TOOL, ROOM_PLAN_TOOL)
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    call_id = message.tool_call_id
    if is_private_egress_identifier(call_id):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    await inspect_text(policy, call_id, identifier="runtime", direction=direction)
    if message.id is not None:
        if is_private_egress_identifier(message.id):
            raise GateRejected(GateReason.POLICY_BLOCKED)
        kind = "server" if is_auto_message_id(message.id) else "runtime"
        await inspect_text(policy, message.id, identifier=kind, direction=direction)
    if message.name == ROOM_PLAN_TOOL:
        if message.status != "success" or message.content not in (
            ROOM_PLAN_SAVED,
            ROOM_PLAN_COMPLETED,
        ):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        content = message.content
    elif message.name == ROOM_NEWS_TOOL:
        content = checked_room_news_result(message)
        if await checked_message_text(policy, content, direction=direction) != content:
            raise GateRejected(GateReason.POLICY_BLOCKED)
    elif message.name == "current_datetime":
        rejected = message.content.startswith("User rejected the tool call")
        if message.status != ("error" if rejected else "success"):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        from app.conversation_gate.room_approval_checkpoint import checked_room_clock_result

        content = await checked_room_clock_result(
            policy, message.content, direction=direction, call_id=call_id
        )
    else:
        if message.status != "success":
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        content = await checked_message_text(policy, message.content, direction=direction)
    return ToolMessage(
        id=message.id,
        name=message.name,
        content=content,
        tool_call_id=call_id,
        status=message.status,
    )


async def checked_room_ai_message(
    policy: GatePolicy, message: AIMessage, *, direction: Direction, server_metadata: bool
) -> AIMessage:
    from app.conversation_gate.history_messages import tool_history_text
    from app.conversation_gate.model_messages import safe_message
    from app.schemas.conversation_graph_input import CHECKPOINT_TOOL_BLOCK_MARKER

    if (
        message.invalid_tool_calls
        or len(message.tool_calls) != 1
        or CHECKPOINT_TOOL_BLOCK_MARKER in message.response_metadata
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    call = await checked_room_call(policy, dict(message.tool_calls[0]), direction=direction)
    text_message = message.model_copy(
        update={
            "content": tool_history_text(message),
            "tool_calls": [],
            "additional_kwargs": {
                k: v for k, v in message.additional_kwargs.items() if k != "tool_calls"
            },
        }
    )
    safe = await safe_message(
        policy, text_message, direction=direction, server_metadata=server_metadata
    )
    if not isinstance(safe, AIMessage):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return safe.model_copy(update={"tool_calls": [call]})
