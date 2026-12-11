"""Bind a private Room connection wait to its registered tool and native guard task."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, TypeGuard
from uuid import UUID

from langchain_core.messages import ToolMessage
from langgraph.checkpoint.serde.types import INTERRUPT, RESUME, TASKS
from langgraph.types import Interrupt, Send

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_news_approval import (
    NEWS_APPROVAL_NODE,
    checked_news_approval,
    is_news_approval,
)
from app.conversation_gate.room_news_fields import (
    ROOM_NEWS_TOOL,
    checked_room_news_call,
    checked_room_news_result,
)
from app.conversation_gate.room_question_checkpoint import QUESTION_TASK_PATH
from app.conversation_gate.room_question_fields import room_question_runtime_enabled

_GUARD_NODES = ("ConnectionGuardMiddleware.after_model", "HumanInTheLoopMiddleware.after_model")
NEWS_APPROVAL_PATH = f"~__pregel_pull, {NEWS_APPROVAL_NODE}"
_MAX_ATTEMPTS = 512
_SLOT = re.compile(r"[0-9a-f]{32}")
_DEFINITION = re.compile(r"[A-Za-z0-9_.:-]{1,80}")


def _invalid() -> GateRejected:
    return GateRejected(GateReason.UNSUPPORTED_FIELD)


def _canonical_uuid(value: object) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class RoomNewsBinding:
    credential_id: str
    tenant_id: str
    guard_node: str

    @property
    def guard_path(self) -> str:
        return f"~__pregel_pull, {self.guard_node}"


def room_news_bound(
    graph: Any,
    policy: GatePolicy | None = None,
    *,
    thread_id: str | None = None,
    run_id: str | None = None,
) -> RoomNewsBinding | None:
    nodes = getattr(graph, "nodes", None)
    if not isinstance(nodes, Mapping):
        return None
    registered = getattr(getattr(nodes.get("tools"), "bound", None), "tools_by_name", None)
    if not isinstance(registered, Mapping) or ROOM_NEWS_TOOL not in registered:
        return None
    from app.agent_runtime.room_news_connection import (
        is_room_news_tool,
        room_news_context,
        room_news_credential_id,
        room_news_tool_id,
    )
    from app.agent_runtime.runtime.connection_guard import ConnectionGuardMiddleware

    tool = registered[ROOM_NEWS_TOOL]
    credential_id, tool_id = room_news_credential_id(tool), room_news_tool_id(tool)
    context = room_news_context(tool)
    if (
        not is_room_news_tool(tool, policy=policy)
        or context is None
        or context.identity_mode != "per_user"
        or context.run_id is None
        or context.credential_subject_user_id != context.user_id
        or (
            thread_id is not None
            and (str(context.conversation_id), str(context.run_id)) != (thread_id, run_id)
        )
        or not isinstance(credential_id, UUID)
        or not isinstance(tool_id, UUID)
    ):
        return None
    for name in _GUARD_NODES:
        method = getattr(getattr(nodes.get(name), "bound", None), "afunc", None)
        guard = getattr(method, "__self__", None)
        if (
            type(guard) is not ConnectionGuardMiddleware
            or getattr(method, "__func__", None) is not ConnectionGuardMiddleware.aafter_model
            or f"{guard.name}.after_model" != name
        ):
            continue
        guard_policy = guard.policy
        target = guard_policy.guarded.get(ROOM_NEWS_TOOL)
        if (
            not guard_policy.interactive
            or ROOM_NEWS_TOOL in guard_policy.denied
            or target is None
            or target.name != ROOM_NEWS_TOOL
            or target.resource_type != "tool"
            or target.resource_name != ROOM_NEWS_TOOL
            or target.resource_id != str(tool_id)
            or target.credential_mode != "per_user"
            or target.credential_id != str(credential_id)
            or guard_policy.actor_user_id != str(context.user_id)
            or target.account_user_id != str(context.credential_subject_user_id)
            or target.tenant_id != str(context.tenant_id)
        ):
            return None
        return RoomNewsBinding(str(credential_id), str(context.tenant_id), name)
    return None


def checked_room_connection_payload(
    policy: GatePolicy, payload: object, *, credential_id: str
) -> dict[str, Any]:
    if not room_question_runtime_enabled(policy) or type(payload) is not dict:
        raise _invalid()
    if (
        set(payload)
        != {"type", "reason", "items", "allowed_decisions", "attempt", "auth_request_id"}
        or payload["type"] != "auth_required"
        or payload["reason"] not in ("expired", "auth_needed")
        or payload["allowed_decisions"] != ["respond"]
        or type(payload["attempt"]) is not int
        or not 1 <= payload["attempt"] <= _MAX_ATTEMPTS
        or not isinstance(payload["auth_request_id"], str)
        or not _SLOT.fullmatch(payload["auth_request_id"])
        or not _canonical_uuid(credential_id)
    ):
        raise _invalid()
    items = payload["items"]
    # The guard names the tool's id since connection cards (the guard node check pins the
    # id to the news tool); checkpoints stored before that carry no id.
    first = items[0] if type(items) is list and items and type(items[0]) is dict else {}
    resource_id = first.get("resource_id")
    if "resource_id" in first and not (
        isinstance(resource_id, str) and _canonical_uuid(resource_id)
    ):
        raise _invalid()
    # Guard items name the credential definition since connection cards; older ones do not.
    definition_key = first.get("definition_key")
    if "definition_key" in first and not (
        isinstance(definition_key, str) and _DEFINITION.fullmatch(definition_key)
    ):
        raise _invalid()
    for kind in ("api_key", "binding"):
        if kind == "binding" and payload["reason"] != "auth_needed":
            continue
        expected: dict[str, Any] = {
            "resource_type": "tool",
            "resource_name": ROOM_NEWS_TOOL,
            "tool_names": [ROOM_NEWS_TOOL],
            "credential_id": credential_id,
            "fixable_by": "me",
            "connect": {"kind": kind},
        }
        if resource_id is not None:
            expected["resource_id"] = resource_id
        if definition_key is not None:
            expected["definition_key"] = definition_key
        if items == [expected]:
            return {**payload, "items": [expected], "allowed_decisions": ["respond"]}
    raise _invalid()


def checked_room_connection_slot(
    policy: GatePolicy,
    slot: object,
    *,
    credential_id: str,
    guard_node: str | None = None,
    task_id: str,
) -> dict[str, Any]:
    if (
        type(slot) is not Interrupt
        or slot.response_schema is not None
        or not _canonical_uuid(task_id)
    ):
        raise _invalid()
    payload = checked_room_connection_payload(policy, slot.value, credential_id=credential_id)
    for name in _GUARD_NODES:
        if guard_node is not None and name != guard_node:
            continue
        namespace = f"{name}:{task_id}"
        if Interrupt.from_ns(None, namespace).id != payload["auth_request_id"]:
            continue
        if payload["attempt"] > 1:
            namespace = f"{namespace}|{payload['attempt'] - 1}"
        if Interrupt.from_ns(None, namespace).id == slot.id:
            return payload
    raise _invalid()


def _is_news_send(value: object) -> TypeGuard[Send]:
    return (
        type(value) is Send
        and type(value.arg) is list
        and len(value.arg) == 1
        and isinstance(value.arg[0], Mapping)
        and value.arg[0].get("name") == ROOM_NEWS_TOOL
    )


def news_channel_kind(key: str, value: Any) -> str | None:
    if key == TASKS and (
        _is_news_send(value)
        or (type(value) is list and len(value) == 1 and _is_news_send(value[0]))
    ):
        return "dispatch"
    if key == INTERRUPT and type(value) in (tuple, list) and len(value) == 1:
        item = value[0]
        if type(item) is Interrupt and isinstance(item.value, Mapping):
            if item.value.get("type") == "auth_required":
                return "connection"
            if is_news_approval(item.value):
                return "approval"
    if key == RESUME and type(value) is list and value and isinstance(value[0], Mapping):
        decisions = value[0].get("decisions")
        if (
            type(decisions) is list
            and decisions
            and isinstance(decisions[0], Mapping)
            and "attempt" in decisions[0]
        ):
            return "connection"
    return None


def check_news_result_source(value: Any, task_path: str, binding: RoomNewsBinding) -> None:
    if not isinstance(value, (tuple, list)):
        return
    for item in value:
        if not isinstance(item, ToolMessage) or item.name != ROOM_NEWS_TOOL:
            continue
        content = checked_room_news_result(item)
        if item.status == "success":
            source = QUESTION_TASK_PATH
        elif content.startswith("User rejected the tool call"):
            source = NEWS_APPROVAL_PATH
        elif content.startswith(
            (
                f"[Connection Guard] {ROOM_NEWS_TOOL}: skipped:",
                f"[Connection Guard] {ROOM_NEWS_TOOL}: cancelled:",
            )
        ):
            source = binding.guard_path
        elif task_path in (binding.guard_path, QUESTION_TASK_PATH):
            continue
        else:
            raise _invalid()
        if task_path != source:
            raise _invalid()


async def checked_news_channel(
    policy: GatePolicy,
    key: str,
    value: Any,
    binding: RoomNewsBinding,
    *,
    task_id: str | None,
) -> Any:
    if not room_question_runtime_enabled(policy) or binding.tenant_id != str(policy.tenant_id):
        raise _invalid()
    if key == TASKS:
        listed = type(value) is list and len(value) == 1
        send = value[0] if listed else value
        if not _is_news_send(send) or send.node != "tools" or send.timeout is not None:
            raise _invalid()
        checked = Send(
            "tools", [await checked_room_news_call(policy, send.arg[0], direction="egress")]
        )
        return [checked] if listed else checked
    if key == INTERRUPT and type(value) in (tuple, list) and len(value) == 1:
        slot = value[0]
        if type(slot) is not Interrupt or slot.response_schema is not None or task_id is None:
            raise _invalid()
        if isinstance(slot.value, Mapping) and slot.value.get("type") == "auth_required":
            payload = checked_room_connection_slot(
                policy,
                slot,
                credential_id=binding.credential_id,
                guard_node=binding.guard_node,
                task_id=task_id,
            )
        else:
            if not _canonical_uuid(task_id):
                raise _invalid()
            if slot.id != Interrupt.from_ns(None, f"{NEWS_APPROVAL_NODE}:{task_id}").id:
                raise _invalid()
            payload = await checked_news_approval(policy, slot.value)
        return [Interrupt(value=payload, id=slot.id)]
    if key == RESUME and type(value) is list and 1 <= len(value) <= _MAX_ATTEMPTS:
        for attempt, answer in enumerate(value, 1):
            if type(answer) is not dict or set(answer) != {"decisions"}:
                raise _invalid()
            decisions = answer["decisions"]
            if type(decisions) is not list or len(decisions) != 1 or type(decisions[0]) is not dict:
                raise _invalid()
            decision = decisions[0]
            if (
                set(decision) != {"type", "message", "attempt"}
                or decision["type"] != "respond"
                or decision["message"] not in ("retry", "skip", "cancel")
                or type(decision["attempt"]) is not int
                or decision["attempt"] != attempt
                or (attempt < len(value) and decision["message"] != "retry")
            ):
                raise _invalid()
        return value
    raise _invalid()
