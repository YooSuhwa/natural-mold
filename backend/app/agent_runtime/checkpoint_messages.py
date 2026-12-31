"""Read committed messages from full and delta LangGraph checkpoints."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.channels.delta import DeltaChannel
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple
from langgraph.graph.message import _messages_delta_reducer

from app.agent_runtime.lease_checkpoint_saver import LeaseCheckpointSaver
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY


async def run_checkpoint(
    conversation_id: UUID, run_id: UUID, *, saver: BaseCheckpointSaver[Any], tenant_id: UUID
) -> CheckpointTuple | None:
    """Latest committed root checkpoint belonging to this physical run and tenant."""
    thread_id = str(conversation_id)
    root: RunnableConfig = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    identity = {"moldy_run_id": str(run_id), CHECKPOINT_TENANT_KEY: str(tenant_id)}
    kept_by = saver.upstream if isinstance(saver, ProtectedCheckpointSaver) else saver
    if isinstance(kept_by, LeaseCheckpointSaver):
        saved = await saver.aget_tuple(root)
    else:
        matches = [item async for item in saver.alist(root, filter=identity, limit=1)]
        saved = matches[0] if len(matches) == 1 else None
    if saved is None:
        return None
    stored = saved.config.get("configurable", {})
    if (
        stored.get("thread_id") != thread_id
        or stored.get("checkpoint_ns") != ""
        or not saved.checkpoint.get("id")
        or stored.get("checkpoint_id") != saved.checkpoint["id"]
        or any(saved.metadata.get(key) != value for key, value in identity.items())
    ):
        return None
    return saved


async def checkpoint_messages(
    saver: BaseCheckpointSaver[Any], saved: CheckpointTuple
) -> Sequence[Any]:
    reducer = DeltaChannel(lambda base, writes: _messages_delta_reducer(base, list(writes)))
    direct = saved.checkpoint["channel_values"].get("messages")
    if direct is not None:
        return reducer.from_checkpoint(direct).get()
    histories = await saver.aget_delta_channel_history(config=saved.config, channels=["messages"])
    history = histories.get("messages")
    if history is None:
        return ()
    channel = reducer.from_checkpoint(history.get("seed"))
    channel.replay_writes(history["writes"])
    return channel.get()


def _root_id(config: RunnableConfig | None, thread_id: str) -> str | None:
    values = (config or {}).get("configurable", {})
    if values.get("thread_id") != thread_id or values.get("checkpoint_ns") != "":
        return None
    ident = values.get("checkpoint_id")
    return ident if isinstance(ident, str) and ident else None


async def selected_head(
    saver: BaseCheckpointSaver[Any], thread_id: str, tenant_id: UUID, selected: str | None
) -> CheckpointTuple | None:
    """The newest root checkpoint, if ``selected`` is one of those it grew from."""
    root: RunnableConfig = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    head = current = await saver.aget_tuple(root)
    seen: set[str] = set()
    expected = None
    while current is not None:
        ident = _root_id(current.config, thread_id)
        tenant = current.metadata.get(CHECKPOINT_TENANT_KEY)
        if (
            not ident
            or ident != current.checkpoint.get("id")
            or ident in seen
            or (expected is not None and ident != expected)
            or tenant not in (None, str(tenant_id))
        ):
            return None
        if selected is None or ident == selected:
            return head
        seen.add(ident)
        expected = _root_id(current.parent_config, thread_id)
        if expected is None:
            return None
        current = await saver.aget_tuple(
            {"configurable": {**root["configurable"], "checkpoint_id": expected}}
        )
    return None
