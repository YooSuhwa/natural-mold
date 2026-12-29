"""The span of one subagent, so a trace shows which calls were its own."""

from collections.abc import Awaitable
from typing import Any

from langgraph.errors import GraphBubbleUp

from app.observability.otlp import CURRENT, fail, observe, set_values


async def in_child_span[Answer](child_id: Any, call_id: str, child: Awaitable[Answer]) -> Answer:
    with observe(CURRENT.get(), "agent", "agent.child") as span:
        set_values(span, child_id=child_id, tool_call_id=call_id)
        try:
            answer = await child
        except GraphBubbleUp:
            set_values(span, state="waiting")
            raise
        except Exception:
            fail(span, "child_failed")
            raise
        if getattr(answer, "status", None) == "error":
            fail(span, "child_failed")
        return answer
