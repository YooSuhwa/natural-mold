"""A scheduled run does not use a tier 3 tool that no administrator preapproved.

Nobody reads such a call before it is made, so it does not wait in the approval inbox: the
agent gets a BLOCKED answer and can do something else. A run that a person continued by
answering a card is still the schedule's run and keeps the rule. Only the tool on that card
goes on to its approval, as with the cards an earlier version left in the inbox.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from langchain.agents.middleware import AgentMiddleware
from langchain_core.tools import BaseTool

from app.approvals.asked_calls import asked_cards
from app.approvals.tool_modes import ToolApprovalPlan
from app.approvals.unattended import blocked_result
from app.tools.keys import part_named, parts_of

REASON: Final = (
    "이 도구는 3등급이라 관리자가 미리 허용해야 예약 실행에서 쓸 수 있습니다. 실행하지 "
    "않았습니다. 다른 방법을 찾거나, 사람이 할 일로 남기세요."
)
_UNSCHEDULED: Final = "tier3_unscheduled"


@dataclass(frozen=True, slots=True)
class Refusals:
    """Per tool name: whether its calls are refused, and the same for each part it has."""

    tools: Mapping[str, tuple[bool, Mapping[str, bool]]]

    def cover(self, call: Mapping[str, Any]) -> bool:
        name = str(call.get("name"))
        whole, parts = self.tools.get(name, (False, {}))
        return parts.get(part_named(name, call.get("args")) or "", whole)

    def unasked(self, interrupt_on: Mapping[str, Any]) -> dict[str, Any] | None:
        """The approvals without the refused calls: there is nothing to decide about them."""
        result = dict(interrupt_on)
        for name, (whole, parts) in self.tools.items():
            entry = result.pop(name, None)
            if entry and not (whole and all(parts.values())):
                result[name] = self._others(entry if isinstance(entry, Mapping) else {})
        return result or None

    def _others(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        asks = entry.get("when")

        def when(request: Any) -> bool:
            if self.cover(request.tool_call):
                return False
            return bool(asks(request)) if callable(asks) else True

        return {"allowed_decisions": ["approve", "reject"], **entry, "when": when}


def schedule_refusals(
    plan: ToolApprovalPlan, tools: Iterable[BaseTool], *, root: bool = True
) -> Refusals | None:
    """What a scheduled run must not call among these tools; ``None`` when there is nothing."""
    if plan.path != "trigger":
        return None
    asked = {name for card in asked_cards() for name, _ in card.calls}
    refused = {}
    for tool in tools:
        if tool.name in asked:
            continue
        whole = plan.decide(tool, root=root).layer == _UNSCHEDULED
        parts = {
            slug: plan.decide_part(part, tool, root=root).layer == _UNSCHEDULED
            for slug, part in parts_of(tool).items()
        }
        if whole or any(parts.values()):
            refused[tool.name] = whole, parts
    return Refusals(refused) if refused else None


class ScheduleTierMiddleware(AgentMiddleware):
    def __init__(self, refusals: Refusals) -> None:
        super().__init__()
        self.refusals = refusals

    @property
    def name(self) -> str:
        return "MoldyScheduleTierMiddleware"

    def wrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        call = request.tool_call
        return blocked_result(call, REASON) if self.refusals.cover(call) else handler(request)

    async def awrap_tool_call(self, request: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        call = request.tool_call
        if self.refusals.cover(call):
            return blocked_result(call, REASON)
        return await handler(request)


def refuse_unscheduled(
    plan: ToolApprovalPlan,
    *,
    tools: Iterable[BaseTool],
    interrupt_on: dict[str, Any] | bool | None,
    middleware: list[Any],
    subagents: list[dict[str, Any]],
) -> tuple[dict[str, Any] | bool | None, list[Any], list[dict[str, Any]]]:
    """``(interrupt_on, middleware, subagents)`` of a scheduled run; any other stays as it is."""
    children = []
    for spec in subagents:
        compiled = "runnable" in spec or "graph_id" in spec
        own = None if compiled else schedule_refusals(plan, spec.get("tools") or [], root=False)
        if own is not None:
            stack = [ScheduleTierMiddleware(own), *(spec.get("middleware") or [])]
            spec = {**spec, "middleware": stack}
            if isinstance(asks := spec.get("interrupt_on"), dict):
                spec["interrupt_on"] = own.unasked(asks)
        children.append(spec)
    refusals = schedule_refusals(plan, tools)
    if refusals is not None:
        middleware = [ScheduleTierMiddleware(refusals), *middleware]
        if isinstance(interrupt_on, dict):
            interrupt_on = refusals.unasked(interrupt_on)
    return interrupt_on, middleware, children


__all__ = [
    "REASON",
    "Refusals",
    "ScheduleTierMiddleware",
    "refuse_unscheduled",
    "schedule_refusals",
]
