"""Checked provider and ToolNode fields for the requester's news count tool."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from langchain_core.messages import ToolMessage

from app.agent_runtime.runtime.connection_guard_items import ARTIFACT_KEY, DETAILS
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text, is_private_egress_identifier
from app.conversation_gate.policy import Direction, GatePolicy
from app.conversation_gate.room_question_fields import room_question_runtime_enabled
from app.conversation_gate.stream_text import checked_message_text

ROOM_NEWS_TOOL = "naver_search_news"
_CALL_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,199}")
_COUNT = re.compile(r"0|[1-9][0-9]{0,18}")
_GUARD_CODES = (
    "skipped",
    "cancelled",
    "permission_required",
    "authz_unavailable",
    "tool_not_allowed",
)


def _unsupported() -> GateRejected:
    return GateRejected(GateReason.UNSUPPORTED_FIELD)


def room_news_query(args: object) -> str:
    if not isinstance(args, Mapping) or set(args) != {"query"}:
        raise _unsupported()
    query = args["query"]
    if not isinstance(query, str):
        raise _unsupported()
    if len(query) > 200:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    if not query.strip() or any(not ch.isprintable() for ch in query):
        raise _unsupported()
    return query


async def checked_room_news_call(
    policy: GatePolicy, call: object, *, direction: Direction
) -> dict[str, Any]:
    if (
        not room_question_runtime_enabled(policy)
        or not isinstance(call, Mapping)
        or set(call) - {"name", "args", "id", "type"}
        or call.get("name") != ROOM_NEWS_TOOL
        or call.get("type", "tool_call") != "tool_call"
        or not isinstance(ident := call.get("id"), str)
        or not _CALL_ID.fullmatch(ident)
    ):
        raise _unsupported()
    if is_private_egress_identifier(ident):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    checked_id = await inspect_text(policy, ident, identifier="runtime", direction=direction)
    query = await checked_message_text(
        policy, room_news_query(call.get("args")), direction=direction
    )
    args = {"query": query}
    room_news_query(args)
    return {"name": ROOM_NEWS_TOOL, "args": args, "id": checked_id, "type": "tool_call"}


def _guard_code(content: str) -> str | None:
    for code in _GUARD_CODES:
        if content == f"[Connection Guard] {ROOM_NEWS_TOOL}: {code}: {DETAILS[code]}":
            return code
    return None


def is_room_news_rejection(content: str, call_id: str) -> bool:
    return bool(_CALL_ID.fullmatch(call_id)) and (
        _guard_code(content) is not None
        or content
        == (
            f"User rejected the tool call for `{ROOM_NEWS_TOOL}` with id {call_id}. "
            "The tool was not executed. Do not retry this tool call unless the user "
            "explicitly requests it."
        )
    )


def checked_room_news_result(message: ToolMessage) -> str:
    content = message.content
    if (
        message.name != ROOM_NEWS_TOOL
        or not isinstance(content, str)
        or not _CALL_ID.fullmatch(message.tool_call_id)
    ):
        raise _unsupported()
    if message.status == "success":
        if message.artifact is not None or not _COUNT.fullmatch(content) or int(content) >= 2**63:
            raise _unsupported()
        return content
    if message.status != "error" or not is_room_news_rejection(content, message.tool_call_id):
        raise _unsupported()
    # Native serializations can omit the artifact. When present, it must describe the
    # exact typed refusal. Neither the artifact nor any provider body goes to the model.
    code = _guard_code(content)
    if message.artifact is not None and (
        code is None or message.artifact != {ARTIFACT_KEY: {"code": code}}
    ):
        raise _unsupported()
    return content
