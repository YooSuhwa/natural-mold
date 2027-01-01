"""Moldy's insertion points inside the Deep Agents middleware stack."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final, NotRequired, TypedDict, Unpack

from langchain.agents.middleware import AgentMiddleware

from app.agent_runtime.runtime.goal_run import GoalRunMiddleware

type Middleware = AgentMiddleware[Any, Any, Any]


class _InputSlots(TypedDict):
    delegated_dispatch: NotRequired[Sequence[Middleware]]
    configured: NotRequired[Sequence[Middleware]]
    answer_observation: NotRequired[Sequence[Middleware]]
    omitted_media: NotRequired[Sequence[Middleware]]
    prepared_goal: NotRequired[Sequence[Middleware]]
    room_instructions: NotRequired[Sequence[Middleware]]
    steer: NotRequired[Sequence[Middleware]]
    attachments: NotRequired[Sequence[Middleware]]
    memory_recall: NotRequired[Sequence[Middleware]]
    shared_memo: NotRequired[Sequence[Middleware]]
    regeneration: NotRequired[Sequence[Middleware]]


SUMMARY_SLOT: Final = "SummarizationMiddleware"


def root_input_stack(**slots: Unpack[_InputSlots]) -> list[Middleware]:
    return [
        *slots.get("delegated_dispatch", ()),
        *slots.get("configured", ()),
        *slots.get("answer_observation", ()),
        *slots.get("omitted_media", ()),
        *slots.get("prepared_goal", ()),
        *slots.get("room_instructions", ()),
        *slots.get("steer", ()),
        *slots.get("attachments", ()),
        *slots.get("memory_recall", ()),
        *slots.get("shared_memo", ()),
        *slots.get("regeneration", ()),
    ]


def place_goal_restrictions(original: Sequence[Any], stack: list[Any]) -> list[Any]:
    """The goal check wraps anything that may execute a tool without delegating."""
    restrictions = [item for item in original if isinstance(item, GoalRunMiddleware)]
    if not restrictions:
        return stack
    return restrictions + [item for item in stack if not isinstance(item, GoalRunMiddleware)]


def place_recovery_boundary(stack: Sequence[Any], boundary: Middleware) -> list[Any]:
    """Receipts cover calls that passed the guardrail and connection checks."""
    return [*stack, boundary]


def place_summarizer(stack: Sequence[Any], summarizer: Middleware) -> list[Any]:
    """Deep Agents installs a replacement at its native summary position by name."""
    return [*(item for item in stack if getattr(item, "name", None) != SUMMARY_SLOT), summarizer]


def place_tool_search(middleware: Sequence[Any], search: Sequence[Any]) -> list[Any]:
    """Dispatch has to rewrite calls before the approval hook and shape tools before caching."""
    index = next(
        (i for i, layer in enumerate(middleware) if "PromptCaching" in type(layer).__name__),
        len(middleware),
    )
    return [*middleware[:index], *search, *middleware[index:]]
