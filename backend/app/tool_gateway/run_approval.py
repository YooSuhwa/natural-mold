"""The approval rules of the run a call belongs to, for the check just before it is sent.

The approval step decides with the rules pinned when the run started: the agent's settings, the
tools allowed for the conversation and each tool's default. The gateway reads the company
policy again and has to judge by the same rules, or it would ask about a call that was allowed.
A skill or a built-in tool has no gateway call, so an administrator's permission to run it
without asking is read again here.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.tools import BaseTool

from app.approvals.tool_modes import (
    BUILTIN_TOOLS,
    Decision,
    ToolApprovalPlan,
    decide,
    decide_part,
)
from app.approvals.unattended import UnattendedMode
from app.guardrails.tool_risk import ToolRiskPolicy, level_of
from app.tools.keys import ToolRef, ambiguous_names, part_named, parts_of, ref_of
from app.tools.risk import ToolRiskLevel


@dataclass(frozen=True, slots=True)
class RunApproval:
    """``part``: the skill or child agent the call names, when the tool has such parts.
    ``root``: a child agent keeps the company's rules but not what its parent may skip."""

    call_id: str
    tool: ToolRef
    part: ToolRef | None
    plan: ToolApprovalPlan | None
    unattended: UnattendedMode | None
    ambiguous: bool = False
    root: bool = True

    def decide(
        self, current: ToolRef, level: ToolRiskLevel, company: ToolRiskPolicy | None
    ) -> Decision | None:
        """``None`` when the run has no rules of its own for this resource."""
        plan, called = self.plan, self.part or self.tool
        if plan is None or called.key != current.key:
            return None
        live = replace(
            called,
            effective_tier=current.effective_tier,
            tool_fingerprint=current.tool_fingerprint,
        )
        if self.part is not None:
            return decide_part(
                live,
                self.tool,
                level,
                plan.path,
                settings=plan.settings,
                company=company,
                grants=plan.grants,
                legacy_always=plan.legacy_always,
                root=self.root,
            )
        return decide(
            live,
            level,
            plan.path,
            settings=plan.settings,
            company=company,
            grants=plan.grants,
            legacy_always=plan.legacy_always,
            ambiguous=self.ambiguous,
            root=self.root,
        )


_calling: ContextVar[RunApproval | None] = ContextVar("run_approval", default=None)


@contextmanager
def _during(approval: RunApproval) -> Iterator[None]:
    token = _calling.set(approval)
    try:
        yield
    finally:
        _calling.reset(token)


def run_approval(call_id: str | None) -> RunApproval | None:
    """The rules for this very call. A call made inside another one does not take its rules."""
    found = _calling.get()
    return found if found is not None and call_id and found.call_id == call_id else None


def nobody_answers() -> bool:
    """Whether a card would be shown to nobody, so the call is refused instead."""
    found = _calling.get()
    return found is not None and found.unattended == "block"


class RunApprovalMiddleware(AgentMiddleware):
    def __init__(
        self,
        plan: ToolApprovalPlan | None,
        unattended: UnattendedMode | None,
        tools: Iterable[BaseTool] = (),
        *,
        root: bool = True,
    ) -> None:
        super().__init__()
        self.plan = plan
        self.unattended: UnattendedMode | None = unattended
        self.root = root
        self.shared = ambiguous_names(ref_of(tool) for tool in [*tools, *BUILTIN_TOOLS])

    def _of(self, request: Any) -> RunApproval:
        call = request.tool_call
        tool = request.tool if request.tool is not None else str(call.get("name"))
        ref = ref_of(tool)
        return RunApproval(
            str(call.get("id") or ""),
            ref,
            parts_of(tool).get(part_named(ref.name, call.get("args")) or ""),
            self.plan,
            self.unattended,
            ambiguous=ref.name in self.shared,
            root=self.root,
        )

    def _preapproved(self, request: Any, approval: RunApproval) -> bool:
        """Whether only an administrator's permission lets this call run without asking. The
        gateway reads it for its own tools, and a planned skill call has its own check."""
        from app.skills.execution.skill_dispatch import active

        tool, plan = request.tool, self.plan
        if plan is None or tool is None or getattr(tool, "descriptor", None) is not None:
            return False
        found = approval.decide(approval.part or approval.tool, level_of(tool), plan.company)
        return found is not None and found.layer == "tier3_preapproved" and active() is None

    def wrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        with _during(self._of(request)):
            return handler(request)

    async def awrap_tool_call(self, request: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        approval = self._of(request)
        with _during(approval):
            if not self._preapproved(request, approval):
                return await handler(request)
            from app.tool_gateway.native_approval import reviewed

            return await reviewed(request, handler, preapproved=True)


def with_run_approval(
    middleware: list[Any],
    tools: Iterable[BaseTool],
    plan: ToolApprovalPlan | None,
    unattended: UnattendedMode | None,
    *,
    root: bool = True,
) -> list[Any]:
    """``middleware`` applying the run's rules at the call, when a tool here is judged there."""
    tools = list(tools)
    company = plan.company if plan is not None else None
    judged = any(getattr(tool, "descriptor", None) is not None for tool in tools) or (
        company is not None and any(one.preapprove_tier3 for one in company.tools.values())
    )
    if not judged or (plan is None and unattended is None):
        return middleware
    return [*middleware, RunApprovalMiddleware(plan, unattended, tools, root=root)]


__all__ = [
    "RunApproval",
    "RunApprovalMiddleware",
    "nobody_answers",
    "run_approval",
    "with_run_approval",
]
