"""Read committed messages from full and delta LangGraph checkpoints."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langgraph.channels.delta import DeltaChannel
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple
from langgraph.graph.message import _messages_delta_reducer  # noqa: PLC2701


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
