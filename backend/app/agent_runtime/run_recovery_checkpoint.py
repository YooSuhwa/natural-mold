"""Proof that a root graph can continue the same ordinary chat turn after owner loss."""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
    convert_to_messages,
)
from langgraph.checkpoint.base import CheckpointTuple
from langgraph.types import Overwrite

from app.agent_runtime.chat_steer_model_delivery import run_receipt, steer_message_id
from app.agent_runtime.message_ids import is_auto_message_id, is_unnamed
from app.agent_runtime.model_input_receipt import text_digest
from app.agent_runtime.recovery_stream import recovery_stream_cursor
from app.agent_runtime.runtime_config import AgentConfig
from app.chat_recovery.checkpoint_errors import RecoveryCheckpointBlocked
from app.chat_recovery.fence import current_run_fence
from app.chat_recovery.steer_delivery import verified_attachment_kwargs
from app.schemas.conversation_graph_input import (
    STEER_INPUT_MARKER,
    STEER_RECEIPTS_CHANNEL,
    validated_steer_metadata,
)
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY

RECOVER_GRAPH_HEAD = object()
_INPUT_RUN_KEY = "moldy_recovery_input_run"


def recoverable_input_id(run_id: uuid.UUID) -> str:
    return str(uuid.uuid5(run_id, "chat-recovery-input"))


def bind_recoverable_input(messages: list[BaseMessage], run_id: str | None) -> None:
    """Pin only the new user message of an enrolled direct chat."""
    fence = current_run_fence()
    if fence is None:
        return
    if (
        run_id != str(fence.run_id)
        or len(messages) != 1
        or not isinstance(messages[0], HumanMessage)
    ):
        raise RecoveryCheckpointBlocked()
    human = messages[0]
    if is_unnamed(human.id):
        human.id = recoverable_input_id(fence.run_id)
    human.response_metadata = {**human.response_metadata, _INPUT_RUN_KEY: str(fence.run_id)}


async def bind_recoverable_state_input(
    payload: Any, run_id: str | None, agent: Any, config: dict[str, Any]
) -> Any:
    """Normal chat sends a state dictionary. Bind its human before graph admission."""
    fence = current_run_fence()
    if fence is None:
        return payload
    if (
        not isinstance(payload, dict)
        or set(payload) != {"messages"}
        or not isinstance(payload["messages"], list)
    ):
        raise RecoveryCheckpointBlocked()
    messages = convert_to_messages(payload["messages"])
    supplied_id = messages[0].id if len(messages) == 1 else None
    if is_auto_message_id(supplied_id):
        supplied_id = None
    bind_recoverable_input(messages, run_id)
    if supplied_id:
        before = await agent.aget_state(config)
        prior = (before.values or {}).get("messages", [])
        if any(message.id == supplied_id for message in prior):
            messages[0].response_metadata[_INPUT_RUN_KEY] = "existing-message"
        elif (
            (retry := fence.retry_origin)
            and supplied_id == retry.input_id
            and not before.interrupts
            and (head := before.config.get("configurable"))
            and head.get("thread_id") == str(fence.conversation_id)
            and not head.get("checkpoint_ns")
            and (before.metadata or {}).get(CHECKPOINT_TENANT_KEY) == str(fence.tenant.tenant_id)
            and (before.metadata or {}).get("moldy_run_id") == retry.failed_run_id
            and fence.return_sources is not None
            and prior
            and isinstance(last := prior[-1], HumanMessage)
            and not last.name
            and STEER_INPUT_MARKER not in last.response_metadata
            and last.id == retry.failed_input_id
            and last.response_metadata.get(_INPUT_RUN_KEY, retry.failed_run_id)
            == retry.failed_run_id
        ):
            return {"messages": Overwrite(value=[*prior[:-1], *messages])}
    return {"messages": messages}


@dataclass(frozen=True, slots=True)
class TurnTools:
    requested: frozenset[str]
    completed: frozenset[str]
    original_anchor_index: int


def _verified_inputs(
    run_id: uuid.UUID,
    value: object,
    claimed: Mapping[str, str],
    resumable: Collection[str],
) -> list[tuple[str, str, bool]]:
    """Match the ordered graph ledger against the confirmed or pre-dispatch SQL proof."""
    if (
        isinstance(value, dict)
        and value.get("run_id") == str(run_id)
        and value.keys() - {"run_id", "staged", "ids"}
    ):
        raise RecoveryCheckpointBlocked("recovery_steer_unconfirmed")
    receipt = run_receipt(value, run_id)
    if receipt is None:
        raise RecoveryCheckpointBlocked("recovery_steer_unconfirmed")
    ids = receipt["ids"]
    staged = receipt["staged"]
    if any(key not in resumable or claimed.get(key) != digest for key, digest in staged.items()):
        raise RecoveryCheckpointBlocked("recovery_steer_unconfirmed")
    staged_ids = [key for key in claimed if key in staged]
    if [*ids, *staged_ids] != list(claimed):
        raise RecoveryCheckpointBlocked("recovery_steer_unconfirmed")
    return [(raw, claimed[raw], raw in staged) for raw in claimed]


def turn_tools(
    messages: Iterable[BaseMessage],
    run_id: uuid.UUID,
    *,
    steer_receipts: object = None,
    claimed_steers: Mapping[str, str] | None = None,
    steer_attachment_refs: Mapping[str, str] | None = None,
    resumable_steers: Collection[str] = (),
) -> TurnTools:
    """Only the original input and its verified supplemental messages form this turn."""
    anchor = recoverable_input_id(run_id)
    anchor_index = None
    expected = iter(
        _verified_inputs(run_id, steer_receipts, claimed_steers or {}, resumable_steers)
    )
    attachment_refs = steer_attachment_refs or {}
    at_dispatch_boundary = False
    names: dict[str, str] = {}
    completed: set[str] = set()
    for index, message in enumerate(messages):
        if isinstance(message, HumanMessage):
            marker = message.response_metadata.get(_INPUT_RUN_KEY)
            if anchor_index is None:
                if marker == str(run_id) or (marker is None and message.id == anchor):
                    if STEER_INPUT_MARKER in message.response_metadata:
                        raise RecoveryCheckpointBlocked("recovery_steer_unconfirmed")
                    anchor_index = index
                continue
            supplement = next(expected, None)
            if supplement is None:
                if STEER_INPUT_MARKER in message.response_metadata:
                    raise RecoveryCheckpointBlocked("recovery_steer_unconfirmed")
                raise RecoveryCheckpointBlocked()
            key, digest, staged = supplement
            if (
                names.keys() != completed
                or not validated_steer_metadata(message.response_metadata)
                or not verified_attachment_kwargs(
                    message.additional_kwargs, attachment_refs.get(key)
                )
                or message.name is not None
                or message.id != steer_message_id(uuid.UUID(key))
                or not isinstance(message.content, str)
                or text_digest(message.content) != digest
            ):
                raise RecoveryCheckpointBlocked("recovery_steer_unconfirmed")
            at_dispatch_boundary |= staged
            continue
        if anchor_index is None:
            continue
        if at_dispatch_boundary:
            raise RecoveryCheckpointBlocked("recovery_steer_unconfirmed")
        if isinstance(message, AIMessage):
            if message.invalid_tool_calls:
                raise RecoveryCheckpointBlocked()
            for call in message.tool_calls:
                call_id = call.get("id")
                if not call_id or call_id in names:
                    raise RecoveryCheckpointBlocked()
                names[call_id] = call["name"]
        elif isinstance(message, ToolMessage):
            if message.tool_call_id not in names or message.tool_call_id in completed:
                raise RecoveryCheckpointBlocked()
            if message.name == names[message.tool_call_id]:
                completed.add(message.tool_call_id)
    if anchor_index is None:
        raise RecoveryCheckpointBlocked()
    if next(expected, None) is not None:
        raise RecoveryCheckpointBlocked("recovery_steer_unconfirmed")
    return TurnTools(frozenset(names), frozenset(completed), anchor_index)


def checked_head(saved: CheckpointTuple | None, cfg: AgentConfig, run_id: uuid.UUID) -> str:
    if saved is None:
        raise RecoveryCheckpointBlocked()
    configurable = saved.config.get("configurable") or {}
    checkpoint_id = configurable.get("checkpoint_id")
    if not (
        isinstance(checkpoint_id, str)
        and checkpoint_id
        and checkpoint_id == saved.checkpoint.get("id")
        and configurable.get("thread_id") == cfg.thread_id
        and configurable.get("checkpoint_ns") == ""
        and saved.metadata.get(CHECKPOINT_TENANT_KEY) == str(cfg.org_context.tenant_id)
        and saved.metadata.get("moldy_run_id") == str(run_id)
        and saved.metadata.get("source") == "loop"
        and not saved.metadata.get("parents")
    ):
        raise RecoveryCheckpointBlocked()
    for _, channel, _ in saved.pending_writes or ():
        if channel in ("__interrupt__", "__resume__", "__error__"):
            raise RecoveryCheckpointBlocked()
    return checkpoint_id


async def verified_resume_config(
    agent: Any, config: dict[str, Any], cfg: AgentConfig, run_id: str | None
) -> dict[str, Any]:
    """Inspect the current head, then resume without LangGraph time travel.

    Passing an historical checkpoint id explicitly can re-execute successful tasks.
    A current-generation saver guards the head and its writes against a prior worker.
    """
    fence = current_run_fence()
    if fence is None or str(fence.run_id) != run_id or str(fence.conversation_id) != cfg.thread_id:
        raise RecoveryCheckpointBlocked()
    configurable = dict(config["configurable"])
    expected = configurable.pop("checkpoint_id", None)
    if not expected or expected != cfg.checkpoint_id:
        raise RecoveryCheckpointBlocked()
    current = {**config, "configurable": configurable}
    state = await agent.aget_state(current)
    head = state.config.get("configurable") or {}
    metadata = state.metadata or {}
    if not (
        head.get("checkpoint_id") == expected
        and head.get("thread_id") == cfg.thread_id
        and head.get("checkpoint_ns") == ""
        and metadata.get("source") == "loop"
        and metadata.get("moldy_run_id") == run_id
        and metadata.get(CHECKPOINT_TENANT_KEY) == str(fence.tenant.tenant_id)
        and not state.interrupts
        and state.tasks
        and all(not (task.error or task.interrupts or task.state) for task in state.tasks)
    ):
        raise RecoveryCheckpointBlocked()
    messages = state.values.get("messages") if isinstance(state.values, dict) else None
    if not isinstance(messages, Sequence) or not all(isinstance(m, BaseMessage) for m in messages):
        raise RecoveryCheckpointBlocked()
    cursor = recovery_stream_cursor(str(fence.run_id), cfg.thread_id)
    if cursor is None:
        raise RecoveryCheckpointBlocked("recovery_output_started")
    tools = turn_tools(
        messages,
        fence.run_id,
        steer_receipts=state.values.get(STEER_RECEIPTS_CHANNEL),
        claimed_steers=cursor.claimed_steers,
        steer_attachment_refs=cursor.steer_attachment_refs,
        resumable_steers=cursor.resumable_steers,
    )
    if not cursor.visible_tool_call_ids.issubset(tools.requested):
        raise RecoveryCheckpointBlocked("recovery_output_started")
    return current
