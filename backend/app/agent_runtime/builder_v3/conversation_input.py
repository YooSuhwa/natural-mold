"""Carry a durable text turn or verified interrupt answer into the builder graph."""

from typing import Any

from langgraph.types import Command

from app.agent_runtime.builder_v3.interrupts import decisions_to_builder_response
from app.agent_runtime.runtime_config import BuilderGraphConfig
from app.schemas.conversation_resume import Decision

_SCOPE_FIELDS = ("session_id", "user_id", "org_id", "tenant_id")


async def builder_graph_input(
    cfg: BuilderGraphConfig, graph: Any, config: dict[str, Any], submitted: Any
) -> dict[str, Any] | Command:
    state = (await graph.aget_state(config)).values
    if state and any(state.get(key) != cfg.initial_state.get(key) for key in _SCOPE_FIELDS):
        raise ValueError("The builder checkpoint does not match the session")
    if isinstance(submitted, Command):
        if not state or not isinstance(submitted.resume, dict) or not submitted.resume:
            raise ValueError("The builder requires a verified interrupt answer")
        return Command(
            resume={
                interrupt_id: decisions_to_builder_response(
                    [Decision.model_validate(answer) for answer in envelope["decisions"]]
                )
                for interrupt_id, envelope in submitted.resume.items()
            }
        )
    if not isinstance(submitted, dict) or not isinstance(submitted.get("messages"), list):
        raise ValueError("The builder requires a chat message")
    messages = {"messages": submitted["messages"]}
    return messages if state else {**cfg.initial_state, **messages}
