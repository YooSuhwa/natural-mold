"""Protect ordinary root-chat state before either checkpoint blobs or task writes persist."""

from __future__ import annotations

import asyncio
import copy
import re
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage, convert_to_messages
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    DeltaChannelHistory,
    PendingWrite,
)
from langgraph.checkpoint.serde.types import ERROR, TASKS, _DeltaSnapshot

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.history_messages import safe_history_message
from app.conversation_gate.ingress import INSPECTION_TIMEOUT_SECONDS
from app.conversation_gate.model_messages import safe_message
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.stream_text import checked_message_text

_MAX_ITEMS = 512
# A new text-only run can read completed tool messages. Its graph has no consumers for
# these structured working channels and must not inherit their original-bearing blobs.
_TOOL_WORKING_STATE = {"files", "todos", "_blob_payloads"}
_MEMORY_NODE = "MemoryMiddleware.before_agent"


def _require(condition: bool) -> None:
    if not condition:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)


def _bounded(items: Any) -> None:
    if len(items) > _MAX_ITEMS:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)


def _uuid(value: Any) -> str:
    try:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError
    except ValueError:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    return value


def _previous_run_state(
    saved: CheckpointTuple, nodes: set[str]
) -> tuple[Checkpoint, list[PendingWrite]]:
    # Reload the memo from this run's authorized mount. Remove prior versions as well as
    # values: PostgreSQL resolves immutable blobs through the version on the *new* row.
    omitted = _TOOL_WORKING_STATE | {"memory_contents"}
    retired_memory = _MEMORY_NODE not in nodes
    if retired_memory:
        omitted.add(f"branch:to:{_MEMORY_NODE}")
    checkpoint = saved.checkpoint.copy()
    checkpoint["channel_values"] = {
        k: v for k, v in checkpoint["channel_values"].items() if k not in omitted
    }
    checkpoint["channel_versions"] = {
        k: v for k, v in checkpoint["channel_versions"].items() if k not in omitted
    }
    checkpoint["versions_seen"] = {
        node: {k: v for k, v in seen.items() if k not in omitted}
        for node, seen in checkpoint["versions_seen"].items()
        if not (retired_memory and node == _MEMORY_NODE)
    }
    if (updated := checkpoint.get("updated_channels")) is not None:
        checkpoint["updated_channels"] = [key for key in updated if key not in omitted]
    return checkpoint, [item for item in saved.pending_writes or [] if item[1] not in omitted]


@asynccontextmanager
async def _inspection() -> AsyncIterator[None]:
    try:
        async with asyncio.timeout(INSPECTION_TIMEOUT_SECONDS):
            yield
    except TimeoutError:
        raise GateRejected(GateReason.TIMEOUT) from None


class ProtectedCheckpointSaver(BaseCheckpointSaver[Any]):
    """The upstream saver still enforces lease lineage, tenant and worker ownership."""

    def __init__(
        self,
        upstream: BaseCheckpointSaver[Any],
        policy: GatePolicy,
        *,
        thread_id: str,
        run_id: str | None,
    ) -> None:
        super().__init__(serde=upstream.serde)
        self.upstream = upstream
        self.policy = policy
        self.thread_id = thread_id
        self.run_id = run_id
        self._memory_sources: frozenset[str] = frozenset()
        self._nodes: set[str] = {"__input__"}
        self._channels: set[str] = {ERROR, "__no_writes__"}
        self._pending: dict[str, asyncio.Event] = {}
        self._committed: set[str] = set()

    def bind_graph(self, graph: Any, *, memory_sources: Sequence[str] | None = None) -> None:
        self._memory_sources = frozenset(memory_sources or ())
        # Bind to server-compiled names, including the middleware actually installed on this agent.
        self._nodes.update(graph.nodes)
        self._channels.update(graph.channels)

    def with_allowlist(
        self, extra_allowlist: Collection[tuple[str, ...]]
    ) -> ProtectedCheckpointSaver:
        upstream = self.upstream.with_allowlist(extra_allowlist)
        if upstream is self.upstream:
            return self
        clone = copy.copy(self)
        clone.upstream = upstream
        clone.serde = upstream.serde
        return clone

    @property
    def config_specs(self) -> list:
        return self.upstream.config_specs

    def get_next_version(self, current: Any, channel: None) -> Any:
        return self.upstream.get_next_version(current, channel)

    def _config(self, config: RunnableConfig) -> RunnableConfig:
        values = config.get("configurable", {})
        _require(values.get("thread_id") == self.thread_id and not values.get("checkpoint_ns"))
        identity = {"thread_id": self.thread_id, "checkpoint_ns": ""}
        if checkpoint_id := values.get("checkpoint_id"):
            identity["checkpoint_id"] = _uuid(checkpoint_id)
        for key, expected in (
            ("moldy_tenant_id", str(self.policy.tenant_id)),
            ("moldy_run_id", self.run_id),
        ):
            if key in values:
                _require(values[key] == expected and expected is not None)
                identity[key] = _uuid(expected)
        # The Postgres saver implicitly persists extra configurable and metadata scalar fields.
        return {"configurable": identity}

    def _metadata(self, meta: CheckpointMetadata) -> CheckpointMetadata:
        result: dict[str, Any] = {}
        if "source" in meta:
            _require(meta["source"] in ("input", "loop", "fork", "update"))
            result["source"] = meta["source"]
        if "step" in meta:
            _require(type(meta["step"]) is int)
            result["step"] = meta["step"]
        if "parents" in meta:
            _require(meta["parents"] == {})
            result["parents"] = {}
        extras = cast(dict[str, Any], meta)
        if "moldy_tenant_id" in extras:
            _require(extras["moldy_tenant_id"] == str(self.policy.tenant_id))
        for key in ("run_id", "moldy_run_id", "moldy_tenant_id"):
            if key in extras:
                result[key] = _uuid(extras[key])
        if "counters_since_delta_snapshot" in meta:
            counts = meta["counters_since_delta_snapshot"]
            _require(counts.keys() <= self._channels)
            for pair in counts.values():
                _require(len(pair) == 2 and all(type(n) is int and n >= 0 for n in pair))
            result["counters_since_delta_snapshot"] = counts
        return cast(CheckpointMetadata, result)

    async def _messages(self, values: Any, *, history: bool = False) -> list[BaseMessage]:
        _require(isinstance(values, (list, tuple)))
        _bounded(values)
        messages = []
        for item in values:
            if isinstance(item, dict):
                _require(item.get("role") in ("user", "assistant", "system", "human", "ai"))
                try:
                    item = convert_to_messages([item])[0]
                except (ValueError, TypeError, KeyError):
                    raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
            _require(isinstance(item, BaseMessage))
            direction = "egress" if isinstance(item, (AIMessage, ToolMessage)) else "ingress"
            project = safe_history_message if history else safe_message
            messages.append(await project(self.policy, item, direction=direction))
        return messages

    async def _value(self, key: str, value: Any, *, history: bool = False) -> Any:
        _require(key in self._channels)
        snapshot = isinstance(value, _DeltaSnapshot)
        if snapshot:
            value = value.value
        if key == "messages":
            safe = await self._messages(value, history=history or snapshot)
        elif key == "__start__" and isinstance(value, dict) and value.keys() == {"messages"}:
            safe = {"messages": await self._messages(value["messages"])}
        elif key == "memory_contents":
            _require(type(value) is dict and value.keys() <= self._memory_sources)
            _bounded(value)
            safe = {}
            for path, content in value.items():
                _require(isinstance(content, str))
                _require(await checked_message_text(self.policy, path, direction="ingress") == path)
                safe[path] = await checked_message_text(self.policy, content, direction="ingress")
        elif key == ERROR:
            safe = "conversation_gate_run_interrupted"
        elif (
            key == "jump_to"
            and value in ("model", "tools", "end")
            or value is None
            or (key == TASKS and type(value) is list and not value)
            or (key in ("files", "todos", "_blob_payloads") and value in ({}, []))
        ):
            safe = value
        else:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        return _DeltaSnapshot(safe) if snapshot else safe

    def _versions(self, versions: ChannelVersions) -> ChannelVersions:
        _require(versions.keys() <= self._channels)
        for version in versions.values():
            _require(
                type(version) is int
                or (
                    isinstance(version, str)
                    and re.fullmatch(r"[0-9]{1,32}(?:\.[0-9.e+-]{1,32})?", version) is not None
                )
            )
        return versions

    async def _checkpoint(self, checkpoint: Checkpoint, *, history: bool = False) -> Checkpoint:
        _uuid(checkpoint["id"])
        _require(type(checkpoint["v"]) is int and not checkpoint.get("pending_sends"))
        try:
            datetime.fromisoformat(checkpoint["ts"])
            _require(re.fullmatch(r"[0-9T:.+Z-]+", checkpoint["ts"]) is not None)
        except (TypeError, ValueError):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
        seen = checkpoint["versions_seen"]
        _require(seen.keys() <= self._nodes)
        updated = checkpoint.get("updated_channels")
        _require(updated is None or set(updated) <= self._channels)
        return Checkpoint(
            v=checkpoint["v"],
            id=checkpoint["id"],
            ts=checkpoint["ts"],
            channel_values={
                k: await self._value(k, v, history=history)
                for k, v in checkpoint["channel_values"].items()
            },
            channel_versions=self._versions(checkpoint["channel_versions"]),
            versions_seen={k: self._versions(v) for k, v in seen.items()},
            updated_channels=updated,
        )

    async def _writes(self, writes: Sequence[PendingWrite]) -> list[PendingWrite]:
        _bounded(writes)
        return [
            (_uuid(task), key, await self._value(key, value, history=True))
            for task, key, value in writes
        ]

    async def _tuple(self, saved: CheckpointTuple) -> CheckpointTuple:
        # Treat older checkpoint contents as input under the current run's pinned policy.
        checkpoint: Checkpoint = saved.checkpoint
        pending = saved.pending_writes or []
        metadata = self._metadata(saved.metadata)
        if self.run_id is None or metadata.get("moldy_run_id") != self.run_id:
            checkpoint, pending = _previous_run_state(saved, self._nodes)
        async with _inspection():
            safe = saved._replace(
                checkpoint=await self._checkpoint(checkpoint, history=True),
                metadata=metadata,
                pending_writes=await self._writes(pending),
            )
        self._committed.add(safe.checkpoint["id"])
        return safe

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        saved = await self.upstream.aget_tuple(self._config(config))
        return await self._tuple(saved) if saved is not None else None

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,  # noqa: A002
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        checked = self._config(config or {})
        async for saved in self.upstream.alist(
            checked, filter=filter, before=self._config(before) if before else None, limit=limit
        ):
            yield await self._tuple(saved)

    async def aget_delta_channel_history(
        self, *, config: RunnableConfig, channels: Sequence[str]
    ) -> Mapping[str, DeltaChannelHistory]:
        _require(set(channels) <= self._channels)
        rows = await self.upstream.aget_delta_channel_history(
            config=self._config(config), channels=channels
        )
        result: dict[str, DeltaChannelHistory] = {}
        async with _inspection():
            for key, row in rows.items():
                entry: DeltaChannelHistory = {"writes": await self._writes(row["writes"])}
                if "seed" in row:
                    entry["seed"] = await self._value(key, row["seed"], history=True)
                result[key] = entry
        return result

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        checked = self._config(config)
        checkpoint_id = _uuid(checkpoint["id"])
        _require(checkpoint_id not in self._pending)
        # LangGraph may submit writes for this ID while its snapshot is still being inspected.
        done = self._pending[checkpoint_id] = asyncio.Event()
        try:
            async with _inspection():
                safe = await self._checkpoint(checkpoint)
            owned = cast(dict[str, Any], self._metadata(metadata))
            owned["moldy_tenant_id"] = str(self.policy.tenant_id)
            if self.run_id is not None:
                owned["moldy_run_id"] = self.run_id
            stored = await self.upstream.aput(
                checked, safe, cast(CheckpointMetadata, owned), self._versions(new_versions)
            )
            self._committed.add(checkpoint_id)
            return stored
        finally:
            del self._pending[checkpoint_id]
            done.set()

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        checked = self._config(config)
        _uuid(task_id)
        _require(
            not task_path
            or (
                task_path.startswith("~__pregel_pull, ")
                and task_path.removeprefix("~__pregel_pull, ") in self._nodes
            )
        )
        _bounded(writes)
        async with _inspection():
            safe = [(key, await self._value(key, value)) for key, value in writes]
        checkpoint_id = checked.get("configurable", {}).get("checkpoint_id", "")
        if pending := self._pending.get(checkpoint_id):
            await pending.wait()
        # LangGraph can submit tasks for a later superstep even when its snapshot never ran.
        # In particular, a rejected predecessor must not leave orphan Postgres task rows.
        _require(checkpoint_id in self._committed)
        await self.upstream.aput_writes(checked, safe, task_id, task_path)


def protect_checkpointer(
    saver: BaseCheckpointSaver[Any],
    policy: GatePolicy | None,
    *,
    thread_id: str,
    run_id: str | None,
) -> BaseCheckpointSaver[Any]:
    if policy is None or (
        policy.surface != "room_text"
        and not (policy.mode == "enforce" and policy.prohibit_original)
    ):
        return saver
    return ProtectedCheckpointSaver(saver, policy, thread_id=thread_id, run_id=run_id)
