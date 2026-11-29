"""Read committed messages from full and delta LangGraph checkpoints."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.channels.delta import DeltaChannel
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple
from langgraph.graph.message import _messages_delta_reducer  # noqa: PLC2701

from app.agent_runtime.lease_checkpoint_saver import LeaseCheckpointSaver
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY


async def run_checkpoint(
    conversation_id: UUID, run_id: UUID, *, saver: BaseCheckpointSaver[Any], tenant_id: UUID
) -> CheckpointTuple | None:
    """Latest committed root checkpoint belonging to this physical run and tenant."""
    thread_id = str(conversation_id)
    root: RunnableConfig = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    identity = {"moldy_run_id": str(run_id), CHECKPOINT_TENANT_KEY: str(tenant_id)}
    if isinstance(saver, LeaseCheckpointSaver):
        # Filtered history is forbidden on a lease. Its latest root tuple is
        # either one of the lease's own writes or the seed of a previous run.
        saved = await saver.aget_tuple(root)
    else:
        # alist filters in PostgreSQL and orders newest first. Consume the
        # one-row iterator to release its cursor before processing the tuple.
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
    # Match the pinned DeepAgentState reducer. Reading only ancestor writes would
    # count a message later removed by a fork overwrite or summary; consulting
    # pending writes of this checkpoint could instead count an uncommitted step.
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
