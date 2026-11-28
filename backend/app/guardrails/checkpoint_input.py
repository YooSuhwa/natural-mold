"""Mask a newly submitted secret before LangGraph journals its first super-step."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from langchain_core.messages import BaseMessage, HumanMessage, convert_to_messages
from langgraph.types import Overwrite

from app.guardrails.actions import Decision
from app.guardrails.detectors import mask_secret_spans
from app.guardrails.events import EventLog, RunScope, parse_uuid
from app.guardrails.history import current_inputs, message_texts, rebuild
from app.guardrails.rules import RuleSet, Stage
from app.schemas.conversation_graph_input import CHECKPOINT_BLOCK_MARKER

if TYPE_CHECKING:
    from app.agent_runtime.runtime_config import AgentConfig


def checkpoint_refusal(
    messages: Sequence[BaseMessage],
) -> tuple[list[str | int], tuple[Decision, ...]]:
    ids: list[str | int] = []
    decisions: list[Decision] = []
    for index, message in current_inputs(messages):
        marker = message.response_metadata.get(CHECKPOINT_BLOCK_MARKER)
        if isinstance(marker, list):
            for pair in marker:
                if (
                    isinstance(pair, list)
                    and len(pair) == 2
                    and all(isinstance(s, str) for s in pair)
                ):
                    decisions.append(Decision(pair[0], pair[1], "block", 0, 0))
                    ids.append(message.id or index)
    return list(dict.fromkeys(ids)), tuple(decisions)


async def protect_checkpoint_input(cfg: AgentConfig, payload: Any, run_id: str | None) -> Any:
    """Keep graph IDs, prior branch history and reducer operations intact.

    Only the submitted human message is eligible. A persisted server decision lets
    the guard refuse the same turn on replay without having to recover its secret.
    """
    from app.guardrails.run import effective_rules

    if payload is None or cfg.runtime_profile != "standard":
        return payload
    channel = payload.get("messages") if isinstance(payload, dict) else payload
    messages = channel.value if isinstance(channel, Overwrite) else channel
    if not isinstance(messages, list) or not messages:
        return payload
    rules = effective_rules(cfg)
    if rules is None:
        return payload
    stages: tuple[Stage, ...] = ("input", "llm_send")
    for stage in stages:
        rule = rules.rule_for("SECRET", "common", stage)
        if rule and rule.action == "block":
            break
    else:
        return payload
    # An edit wraps its existing branch in Overwrite; only its terminal message is new.
    # Ordinary submissions may prepend user-role resource-context messages.
    start = len(messages) - 1 if isinstance(channel, Overwrite) else 0
    updated = list(messages)
    group = []
    for index in range(start, len(messages)):
        human = _human(messages[index])
        if human is None:
            continue
        masked = await _protect_human(cfg, rules, stage, human, run_id)
        if masked is not None:
            group.extend(masked.response_metadata[CHECKPOINT_BLOCK_MARKER])
            updated[index] = masked
    if not group:
        return payload
    last = _human(updated[-1])
    if last is not None and not last.response_metadata.get(CHECKPOINT_BLOCK_MARKER):
        # A blocked reference belongs to the user's current submission.
        updated[-1] = last.model_copy(
            update={
                "response_metadata": {
                    **last.response_metadata,
                    CHECKPOINT_BLOCK_MARKER: group,
                }
            }
        )
    if isinstance(channel, Overwrite):
        return {**payload, "messages": Overwrite(updated)}
    return {**payload, "messages": updated} if isinstance(payload, dict) else updated


def _human(raw: Any) -> HumanMessage | None:
    if isinstance(raw, HumanMessage):
        return raw
    if isinstance(raw, dict) and (raw.get("role") or raw.get("type")) in ("human", "user"):
        message = convert_to_messages([raw])[0]
        if isinstance(message, HumanMessage):
            return message
    return None


async def _protect_human(
    cfg: AgentConfig, rules: RuleSet, stage: Stage, human: HumanMessage, run_id: str | None
) -> HumanMessage | None:
    from app.guardrails.middleware import Guard

    slots = message_texts(0, human)
    changes = {slot: masked for slot, text in slots if (masked := mask_secret_spans(text)) != text}
    if not changes:
        return None
    scope = RunScope(cfg.org_context, parse_uuid(cfg.thread_id), parse_uuid(cfg.agent_id), run_id)
    guard = Guard(rules, cfg.org_context.tenant_id, scope)
    texts = [text for _, text in slots]
    checked = await guard.check(texts, stage, record=False)
    blocked = sorted(
        {(d.rule, d.entity) for r in checked for d in r.decisions if d.action == "block"}
    )
    if not any(entity == "SECRET" for _, entity in blocked):
        return None
    message_id = human.id or str(uuid4())
    log = EventLog(scope)
    log.add(rules, stage, texts, checked, guard.key, [message_id] * len(texts))
    await log.flush()
    masked = rebuild(human, changes).model_copy(
        update={
            "id": message_id,
            "response_metadata": {
                **human.response_metadata,
                CHECKPOINT_BLOCK_MARKER: [list(pair) for pair in blocked],
            },
        }
    )
    return masked
