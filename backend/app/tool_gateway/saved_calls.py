from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import BaseTool

from app.tool_gateway.registry import ToolNameAmbiguous
from app.tools.keys import ref_of


def resume_names(tools: Sequence[Any]) -> dict[str, str | None]:
    """Old calls can reach only a unique, still available resource in this graph."""
    active: dict[str, dict[str, str]] = defaultdict(dict)
    previous: dict[str, set[str]] = defaultdict(set)
    for tool in tools:
        if not isinstance(tool, BaseTool):
            continue
        ref = ref_of(tool)
        for name in (tool.name, *ref.aliases):
            active[name][ref.key] = tool.name
        if ref.previous:
            previous[ref.previous].add(ref.key)
    renamed: dict[str, str | None] = {}
    for name, targets in active.items():
        if len(targets) > 1:
            renamed[name] = None
        elif name not in targets.values():
            renamed[name] = next(iter(targets.values()))
    for name, keys in previous.items():
        if len(keys) > 1:
            renamed[name] = None
    return renamed


def restore_call_names(
    update: dict[str, Any], names: Mapping[str, str | None], *, verified: Collection[str] = ()
) -> None:
    """Translate only unanswered calls, after matching the original approval card by ID."""
    messages = update.get("messages") or []
    if not names or not messages or not isinstance(messages[0], AIMessage):
        return
    answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
    edits = dict(update.get("hitl_edited_tool_calls") or {})
    message = messages[0]
    calls = []
    for call in message.tool_calls:
        name, call_id = call["name"], call.get("id")
        if not call_id or call_id in answered or name not in names:
            calls.append(call)
            continue
        target = names[name]
        if not target:
            if call_id in verified:
                calls.append(call)
                continue
            edits.pop(call_id, None)
            messages.append(
                ToolMessage(
                    f"{ToolNameAmbiguous.code} 여러 도구가 쓰던 이름입니다. "
                    "도구를 다시 선택하세요.",
                    tool_call_id=call_id,
                    name=name,
                    status="error",
                )
            )
            calls.append(call)
            continue
        calls.append({**call, "name": target})
        if (edit := edits.get(call_id)) and edit.get("name") == name:
            edits[call_id] = {**edit, "name": target}
    update["messages"] = [message.model_copy(update={"tool_calls": calls}), *messages[1:]]
    if edits or "hitl_edited_tool_calls" in update:
        update["hitl_edited_tool_calls"] = edits
