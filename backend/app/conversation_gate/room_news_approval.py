"""Approve the exact query of a registered Room news call in the native HITL node."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain_core.tools import BaseTool

from app.agent_runtime.runtime.connection_guard_order import GuardedApprovalMiddleware
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_news_fields import ROOM_NEWS_TOOL, checked_room_news_call
from app.conversation_gate.room_question_fields import room_question_runtime_enabled

NEWS_APPROVAL_NODE = "GuardedApprovalMiddleware.after_model"
_DESCRIPTION = f"Tool execution requires approval\n\nTool: {ROOM_NEWS_TOOL}\nCall: "


def _invalid() -> GateRejected:
    return GateRejected(GateReason.UNSUPPORTED_FIELD)


def _describe_call(call: Mapping[str, Any], state: Any, runtime: Any) -> str:
    # SDK's default description repeats the arguments and omits the call ID. The
    # requester reviews one call, so two equal queries still have distinct approvals.
    return _DESCRIPTION + call["id"]


def news_approval_config() -> dict[str, Any]:
    return {"allowed_decisions": ["approve", "reject"], "description": _describe_call}


def settle_room_news(
    policy: GatePolicy | None, tools: list[BaseTool], interrupts: dict[str, Any] | bool | None
) -> tuple[list[BaseTool], dict[str, Any] | bool | None, bool]:
    from app.agent_runtime.room_news_connection import is_room_news_tool

    if not any(is_room_news_tool(tool) for tool in tools):
        return tools, interrupts, False
    if (
        room_question_runtime_enabled(policy)
        and isinstance(interrupts, dict)
        and sum(tool.name == ROOM_NEWS_TOOL for tool in tools) == 1
        and (
            interrupts.get(ROOM_NEWS_TOOL) is True
            or interrupts.get(ROOM_NEWS_TOOL)
            in (
                {"allowed_decisions": ["approve", "reject"]},
                {"allowed_decisions": ["reject", "approve"]},
            )
        )
    ):
        return tools, {**interrupts, ROOM_NEWS_TOOL: news_approval_config()}, True
    return [tool for tool in tools if not is_room_news_tool(tool)], interrupts, False


def news_approval_checkpoint_enabled(graph: Any, policy: GatePolicy) -> bool:
    from app.conversation_gate.room_connection_checkpoint import room_news_bound

    if (
        not room_question_runtime_enabled(policy)
        or getattr(graph, "_moldy_room_news_approval", False) is not True
        or not isinstance(getattr(graph, "nodes", None), Mapping)
        or room_news_bound(graph, policy) is None
    ):
        return False
    func = getattr(getattr(graph.nodes.get(NEWS_APPROVAL_NODE), "bound", None), "afunc", None)
    middleware = getattr(func, "__self__", None)
    return (
        type(middleware) is GuardedApprovalMiddleware
        and getattr(func, "__func__", None) is HumanInTheLoopMiddleware.aafter_model
        and middleware.interrupt_mode == "batched"
        and middleware.interrupt_on.get(ROOM_NEWS_TOOL) == news_approval_config()
    )


def is_news_approval(payload: object) -> bool:
    if not isinstance(payload, Mapping):
        return False
    actions = payload.get("action_requests")
    return (
        isinstance(actions, list)
        and len(actions) == 1
        and isinstance(actions[0], Mapping)
        and actions[0].get("name") == ROOM_NEWS_TOOL
    )


async def news_approval_call(policy: GatePolicy, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Derive the reviewed call from the closed native shape before its first store."""
    if not is_news_approval(payload) or set(payload) != {"action_requests", "review_configs"}:
        raise _invalid()
    [action] = payload["action_requests"]
    if (
        set(action) != {"name", "args", "description"}
        or payload["review_configs"]
        != [{"action_name": ROOM_NEWS_TOOL, "allowed_decisions": ["approve", "reject"]}]
        or not isinstance(description := action["description"], str)
        or not description.startswith(_DESCRIPTION)
    ):
        raise _invalid()
    call = {
        "name": ROOM_NEWS_TOOL,
        "args": action["args"],
        "id": description[len(_DESCRIPTION) :],
    }
    return await checked_room_news_call(policy, call, direction="egress")


async def checked_news_approval(policy: GatePolicy, payload: object) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise _invalid()
    call = await news_approval_call(policy, payload)
    return {
        "action_requests": [
            {"name": ROOM_NEWS_TOOL, "args": call["args"], "description": _DESCRIPTION + call["id"]}
        ],
        "review_configs": [
            {"action_name": ROOM_NEWS_TOOL, "allowed_decisions": ["approve", "reject"]}
        ],
    }


async def checked_news_approval_protocol(
    policy: GatePolicy, data: Mapping[str, Any], *, namespace: list[str]
) -> dict[str, Any]:
    ident = data.get("interrupt_id")
    payload = data.get("payload")
    if (
        namespace
        or set(data) != {"interrupt_id", "namespace", "payload"}
        or data["namespace"] != []
        or not isinstance(ident, str)
        or re.fullmatch(r"[0-9a-f]{32}", ident) is None
        or not isinstance(payload, Mapping)
        or payload.get("interrupt_id") != ident
    ):
        raise _invalid()
    await checked_news_approval(
        policy, {key: value for key, value in payload.items() if key != "interrupt_id"}
    )
    return {"interrupt_id": ident, "namespace": [], "payload": {"type": "approval"}}
