"""Select and materialize the exact root checkpoint used by a chat fork."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from fastapi import HTTPException
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.messages.utils import convert_to_messages
from langgraph.channels.delta import DeltaChannel
from langgraph.graph.message import _messages_delta_reducer

from app.conversation_gate.decisions import GateReason, GateRejected
from app.services.thread_branch_service import without_trailing_assistant_messages
from app.team.withdrawn import Marks, left_out
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY

type ForkOperation = Literal["edit", "regenerate"]


def _conflict() -> HTTPException:
    return HTTPException(status_code=409, detail="The conversation branch is no longer available")


def _root_id(config: dict[str, Any] | None, thread_id: str) -> str | None:
    keys = (config or {}).get("configurable", {})
    if keys.get("thread_id") == thread_id and keys.get("checkpoint_ns", "") == "":
        value = keys.get("checkpoint_id")
        if isinstance(value, str) and value:
            return value
    return None


def _ancestors(checkpoint_id: str, parents: dict[str, str | None]) -> Iterator[str]:
    seen: set[str] = set()
    current: str | None = checkpoint_id
    while current is not None:
        if current not in parents or current in seen:
            raise _conflict()
        seen.add(current)
        yield current
        current = parents[current]


@dataclass(slots=True)
class ForkOrigin:
    producer: str | None = None


async def selected_branch_head(
    saver: Any,
    thread_id: str,
    selected: str | None,
    target: str | None,
    expected: str | None,
    *,
    tenant_id: UUID,
    protected_producers: frozenset[str] = frozenset(),
    origin: ForkOrigin | None = None,
) -> str:
    producers: dict[str, str] = {}
    parents: dict[str, str | None] = {}
    invalid: set[str] = set()
    protected: set[str] = set()
    async for row in saver.alist({"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}):
        cid = _root_id(row.config, thread_id)
        if cid is not None:
            producer = row.metadata.get("moldy_run_id")
            if (
                origin is not None
                and isinstance(producer, str)
                and row.metadata.get(CHECKPOINT_TENANT_KEY) == str(tenant_id)
            ):
                producers[cid] = producer
            if protected_producers and (
                not isinstance(producer, str) or producer in protected_producers
            ):
                protected.add(cid)
            if (
                row.metadata.get(CHECKPOINT_TENANT_KEY) not in (None, str(tenant_id))
                or row.checkpoint.get("id") != cid
            ):
                invalid.add(cid)
            parent = _root_id(row.parent_config, thread_id)
            if row.parent_config and parent is None:
                raise _conflict()
            parents[cid] = parent
    if (target is not None and target not in parents) or (
        selected is not None and selected not in parents
    ):
        raise _conflict()
    parent_ids = set(parents.values())
    for leaf in parents:
        if leaf in parent_ids:
            continue
        chain = set(_ancestors(leaf, parents))
        if selected is None or selected in chain:
            if (
                invalid.intersection(chain)
                or (expected is not None and expected != leaf)
                or (target is not None and target not in chain)
            ):
                raise _conflict()
            if protected.intersection(chain):
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            if origin is not None and target:
                child = next((cid for cid in chain if parents[cid] == target), target)
                origin.producer = producers.get(child)
            return leaf
    raise _conflict()


def _checkpoint_messages(value: Any) -> list[BaseMessage]:
    """Older full snapshots may contain nested containers of BaseMessage."""
    if not isinstance(value, list):
        raise _conflict()
    pending: list[Any] = list(reversed(value))
    messages: list[BaseMessage] = []
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            pending.extend(reversed(item))
        elif isinstance(item, BaseMessage):
            messages.append(item)
        elif isinstance(item, dict):
            messages.extend(convert_to_messages([item]))
        else:
            raise _conflict()
    return messages


async def _load_checkpoint_messages(
    saver: Any, thread_id: str, tenant_id: UUID, target: str
) -> list[BaseMessage]:
    config = {
        "configurable": {"thread_id": thread_id, "checkpoint_ns": "", "checkpoint_id": target}
    }
    row = await saver.aget_tuple(config)
    if (
        row is None
        or _root_id(row.config, thread_id) != target
        or row.checkpoint.get("id") != target
        or row.metadata.get(CHECKPOINT_TENANT_KEY) not in (None, str(tenant_id))
    ):
        raise _conflict()
    checkpoint = row.checkpoint
    values = checkpoint["channel_values"]
    channel = DeltaChannel(lambda base, writes: _messages_delta_reducer(base, list(writes)))
    try:
        if "messages" in values:
            state = channel.from_checkpoint(values["messages"])
        elif "messages" in checkpoint["channel_versions"]:
            histories = await saver.aget_delta_channel_history(config=config, channels=["messages"])
            history = histories.get("messages")
            if not history or (history.get("seed") is None and not history["writes"]):
                raise _conflict()
            state = channel.from_checkpoint(history.get("seed"))
            state.replay_writes(history["writes"])
        else:
            state = channel.from_checkpoint(None)
        return _checkpoint_messages(state.get())
    except (KeyError, TypeError, ValueError, NotImplementedError) as exc:
        raise _conflict() from exc


async def load_fork_checkpoint(
    saver: Any,
    *,
    thread_id: str,
    tenant_id: UUID,
    selected: str | None,
    target: str,
    expected: str | None,
    operation: ForkOperation,
    protected_producers: frozenset[str] = frozenset(),
    origin: ForkOrigin | None = None,
) -> tuple[str, list[BaseMessage]]:
    head = await selected_branch_head(
        saver,
        thread_id,
        selected,
        target,
        expected,
        tenant_id=tenant_id,
        protected_producers=protected_producers,
        origin=origin,
    )
    messages = await _load_checkpoint_messages(saver, thread_id, tenant_id, target)
    pending_calls: set[str] = set()
    for message in messages:
        if isinstance(message, AIMessage):
            pending_calls.update(
                call_id for call in message.tool_calls if (call_id := call.get("id"))
            )
        elif isinstance(message, ToolMessage):
            pending_calls.discard(message.tool_call_id)
    if pending_calls:
        raise HTTPException(status_code=409, detail="The checkpoint has an unresolved tool call")

    if operation == "regenerate":
        messages = without_trailing_assistant_messages(messages)
        if not any(isinstance(message, HumanMessage) for message in messages):
            raise HTTPException(
                status_code=422, detail="Regeneration requires an existing user turn"
            )
    return head, messages


async def regeneration_reference(
    saver: Any,
    *,
    thread_id: str,
    tenant_id: UUID,
    verified_head: str,
    history: list[BaseMessage],
    withdrawn: Marks,
) -> AIMessage | None:
    """Find the previous answer for this fork inside the already-verified selected branch.

    One that may rest on what the chat leaves out is not told."""
    messages = await _load_checkpoint_messages(saver, thread_id, tenant_id, verified_head)
    if messages[: len(history)] != history:
        return None
    closed, unclosed = left_out(messages, withdrawn)
    answer = None
    for at, message in enumerate(messages[len(history) :], start=len(history)):
        if isinstance(message, HumanMessage):
            break
        if isinstance(message, AIMessage) and message.content and not message.tool_calls:
            tainted = any(at in stretch for stretch in closed) or any(at >= n for n in unclosed)
            answer = None if tainted else message
    return answer


async def rests_on_left_out(
    saver: Any,
    *,
    thread_id: str,
    tenant_id: UUID,
    checkpoint_id: str,
    answer_id: str,
    withdrawn: Marks,
) -> bool:
    """Whether the answer that a checkpoint keeps under ``answer_id`` may rest on what the chat
    leaves out. One that is not there any more may."""
    try:
        messages = await _load_checkpoint_messages(saver, thread_id, tenant_id, checkpoint_id)
    except HTTPException:
        return True
    at = next((n for n, message in enumerate(messages) if message.id == answer_id), 0)
    closed, unclosed = left_out(messages, withdrawn)
    return any(at in stretch for stretch in closed) or any(at >= start for start in unclosed)


async def saved_answer(
    saver: Any, *, thread_id: str, tenant_id: UUID, checkpoint_id: str, answer_id: str
) -> AIMessage | None:
    """The answer that a checkpoint of this chat keeps under ``answer_id``."""
    try:
        messages = await _load_checkpoint_messages(saver, thread_id, tenant_id, checkpoint_id)
    except HTTPException:
        return None
    return next((m for m in messages if isinstance(m, AIMessage) and m.id == answer_id), None)
