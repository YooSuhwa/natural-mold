"""Project earlier warnings according to the receiving run's pinned template."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, cast

from langchain_core.messages import AIMessage, AnyMessage, BaseMessage, HumanMessage, ToolMessage

from app.guardrails.history import Slot, message_texts, rebuild, without_streamed_arguments
from app.guardrails.rules import Stage
from app.schemas.conversation_graph_input import STEER_INPUT_MARKER

if TYPE_CHECKING:
    from app.guardrails.middleware import Guard

WARNING_PLACEHOLDER = "[가드레일 경고로 이전 메시지 내용이 제외됨]"


def _history_end(messages: Sequence[BaseMessage]) -> int:
    for index in reversed(range(len(messages))):
        message = messages[index]
        if isinstance(message, HumanMessage) and not message.response_metadata.get(
            STEER_INPUT_MARKER
        ):
            # Resource excerpts and the request can arrive as adjacent user messages.
            while index > 0 and isinstance(messages[index - 1], HumanMessage):
                index -= 1
            return index
    return 0


async def replace_prior_warnings(
    guard: Guard, source: Sequence[BaseMessage], guarded: list[AnyMessage]
) -> list[AnyMessage]:
    """Warn on the current turn as usual. Recheck history without duplicating detection records."""
    if not guard.rules.replace_warning_history:
        return guarded
    stages: set[Stage] = {
        stage for rule in guard.rules.rules if rule.action == "warn" for stage in rule.stages
    }
    by_stage: dict[Stage, list[tuple[Slot, str]]] = {stage: [] for stage in stages}
    for index, message in enumerate(source[: _history_end(source)]):
        for slot, text in message_texts(index, message):
            if "llm_send" in stages:
                by_stage["llm_send"].append((slot, text))
            if isinstance(message, HumanMessage):
                stage: Stage = "input"
            elif isinstance(message, ToolMessage):
                stage = "tool_result"
            elif isinstance(message, AIMessage):
                argument = slot.kind == "arg" or (slot.kind == "block" and "input" in slot.key[1:2])
                stage = "tool_args" if argument else "output"
            else:
                continue
            if stage in stages:
                by_stage[stage].append((slot, text))
    changes: dict[int, dict[Slot, str]] = {}
    for stage, slots in by_stage.items():
        if not slots:
            continue
        checked = await guard.check([text for _, text in slots], stage, record=False)
        for (slot, _), result in zip(slots, checked, strict=True):
            if any(d.action == "warn" for d in result.decisions):
                changes.setdefault(slot.message, {})[slot] = WARNING_PLACEHOLDER
    projected = list(guarded)
    for index, edits in changes.items():
        message = guarded[index]
        if isinstance(message, HumanMessage):
            projected[index] = HumanMessage(content=WARNING_PLACEHOLDER, id=message.id)
        elif isinstance(message, ToolMessage):
            projected[index] = ToolMessage(
                content=WARNING_PLACEHOLDER,
                id=message.id,
                tool_call_id=message.tool_call_id,
                name=message.name,
            )
        else:
            updated = rebuild(message, edits)
            if isinstance(message, AIMessage):
                # Keep parsed calls and their IDs; providers may also retain the raw call JSON.
                call_ids = {call_id for call in message.tool_calls if (call_id := call.get("id"))}
                updated = without_streamed_arguments(cast(AIMessage, updated), call_ids)
            projected[index] = updated
    return projected
