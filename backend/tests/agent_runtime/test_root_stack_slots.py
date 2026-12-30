"""The root agent's middleware slots, in the order Deep Agents runs them (D1).

One table for the ordinary chat root, with and without an interactive connection guard.
The order is what Moldy relies on: the app slice sits between Deep Agents' own head and
tail, the approval step sits in the tail's ``HumanInTheLoopMiddleware`` slot, and with an
interactive guard that slot holds the guard while the approval step moves into the app
slice ahead of the company tool risk check. A change to any of this must change the table.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import deepagents.graph as deepagents_graph
import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from app.agent_runtime.lease_middleware_policy import unsupported_middleware
from app.agent_runtime.moldy_platform import tool as platform_tool
from app.agent_runtime.runtime.connection_guard import ConnectionGuardMiddleware
from app.agent_runtime.runtime.connection_guard_order import GuardedApprovalMiddleware
from app.agent_runtime.runtime.connection_guard_policy import ConnectionGuardPolicy
from app.agent_runtime.runtime_agent_builder import build_agent
from app.guardrails.tool_risk import policy_from_actions
from app.tools.risk import ToolRiskLevel, attach_tool_risk, risk_metadata_dict
from tests.test_guardrail_tool_risk import ToolRecordingModel

HEAD = [
    "FilesystemMiddleware",
    "SubAgentMiddleware",
    "_ParentNotifierMiddleware",
    "SummarizationMiddleware",
    "PatchToolCallsMiddleware",
    "TodoListMiddleware",
]
TAIL = [
    "ChildFailureResult",
    "AnthropicPromptCachingMiddleware",
    "BedrockPromptCachingMiddleware",
    "FireworksPromptCachingMiddleware",
    "OpenAIPromptCachingMiddleware",
    "HumanInTheLoopMiddleware",
    "UnsupportedContentMiddleware",
    "ModelRefusalMiddleware",
]
SLOTS = {
    "plain": [*HEAD, "MoldyToolRiskMiddleware", *TAIL],
    "interactive_guard": [*HEAD, "GuardedApprovalMiddleware", "MoldyToolRiskMiddleware", *TAIL],
}


@tool
def lookup(query: str) -> str:
    """Look something up."""
    return "found"


def _root_stack(
    monkeypatch: pytest.MonkeyPatch, middleware: list[Any] | None, *more: Any
) -> list[Any]:
    seen: list[list[Any]] = []
    original = deepagents_graph.create_agent  # pyright: ignore[reportPrivateImportUsage]

    def capture(*args: Any, **kwargs: Any) -> Any:
        seen.append(list(kwargs["middleware"]))
        return original(*args, **kwargs)

    monkeypatch.setattr(deepagents_graph, "create_agent", capture)
    build_agent(
        ToolRecordingModel(responses=[AIMessage(content="done")], offered=[]),
        [attach_tool_risk(lookup, risk_metadata_dict(ToolRiskLevel.READ_ONLY)), *more],
        "You are a test agent.",
        middleware=middleware,
        interrupt_on={"send_mail": True},
        tool_risk=policy_from_actions({"read_only": "approval"}),
    )
    return seen[-1]


def test_the_plain_root_stack(monkeypatch: pytest.MonkeyPatch) -> None:
    stack = _root_stack(monkeypatch, None)
    assert [m.name for m in stack] == SLOTS["plain"]


def test_the_root_stack_with_an_interactive_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    guard = ConnectionGuardMiddleware(ConnectionGuardPolicy(mode="interrupt"))
    stack = _root_stack(monkeypatch, [guard])
    assert [m.name for m in stack] == SLOTS["interactive_guard"]
    assert stack[SLOTS["interactive_guard"].index("HumanInTheLoopMiddleware")] is guard
    [approval] = [m for m in stack if isinstance(m, GuardedApprovalMiddleware)]
    assert set(approval.interrupt_on) >= {"send_mail", "lookup"}


@pytest.mark.parametrize("stack", ["plain", "interactive_guard"])
def test_a_main_chat_answers_refused_calls_before_any_other_app_step(
    monkeypatch: pytest.MonkeyPatch, stack: str
) -> None:
    """The refusals come with the model's answer, so no step may see that answer without them."""
    guard = ConnectionGuardMiddleware(ConnectionGuardPolicy(mode="interrupt"))
    middleware = [guard] if stack == "interactive_guard" else None
    main = _root_stack(monkeypatch, middleware, platform_tool(AsyncMock()))
    names = [m.name for m in main]
    first = names.index("PatchToolCallsMiddleware") + 1
    assert names[first] == "RefusedCalls" and unsupported_middleware([main[first]]) is None
    assert [n for n in names if n not in ("RefusedCalls", "MainProviderBudget")] == SLOTS[stack]
