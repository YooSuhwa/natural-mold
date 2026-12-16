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

from langchain.agents.middleware.todo import TodoListMiddleware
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
from langgraph.checkpoint.serde.types import ERROR, INTERRUPT, RESUME, TASKS, _DeltaSnapshot
from langgraph.types import Overwrite

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.history_messages import safe_history_message
from app.conversation_gate.ingress import INSPECTION_TIMEOUT_SECONDS
from app.conversation_gate.model_messages import safe_message
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_approval_checkpoint import (
    checked_clock_channel,
    clock_channel_kind,
    clock_checkpoint_enabled,
)
from app.conversation_gate.room_connection_checkpoint import (
    NEWS_APPROVAL_PATH,
    RoomNewsBinding,
    check_news_result_source,
    checked_news_channel,
    news_channel_kind,
    room_news_bound,
)
from app.conversation_gate.room_news_fields import ROOM_NEWS_TOOL
from app.conversation_gate.room_peer_checkpoint import checked_peer_channel, peer_channel
from app.conversation_gate.room_peer_fields import ROOM_PEER_TOOL
from app.conversation_gate.room_plan import (
    ROOM_PLAN_TOOL,
    checked_plan_channel,
    plan_channel,
    room_plan_bound,
)
from app.conversation_gate.room_question_checkpoint import (
    QUESTION_TASK_PATH,
    checked_question_channel,
    room_question_bound,
)
from app.conversation_gate.room_question_fields import room_question_runtime_enabled
from app.conversation_gate.stream_text import checked_message_text
from app.conversation_gate.web_content import checked_web_channel

_MAX_ITEMS = 512
_TOOL_WORKING_STATE = {"files", "todos", "_blob_payloads"}
_MEMORY_NODE = "MemoryMiddleware.before_agent"
_TODO_NODE = "TodoListMiddleware.after_model"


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


def _approval_dispatch_paths(graph: Any, approval_nodes: set[str]) -> frozenset[str]:
    if not approval_nodes:
        return frozenset()
    edges = {(edge.source, edge.target) for edge in graph.get_graph().edges}
    senders = {node for node in approval_nodes if (node, "tools") in edges}
    if (_TODO_NODE, "tools") in edges and any(
        (node, _TODO_NODE) in edges for node in approval_nodes
    ):
        bound = graph.nodes[_TODO_NODE].bound
        if (
            getattr(bound.func, "__func__", None) is TodoListMiddleware.after_model
            and getattr(bound.afunc, "__func__", None) is TodoListMiddleware.aafter_model
        ):
            senders.add(_TODO_NODE)
    return frozenset(f"~__pregel_pull, {node}" for node in senders)


def _previous_run_state(
    saved: CheckpointTuple, nodes: set[str]
) -> tuple[Checkpoint, list[PendingWrite]]:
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
        self._web_tools: set[str] = set()
        self._room_peer = False
        self._room_plan = False
        self._room_question = False
        self._clock_paths: frozenset[str] = frozenset()
        self._clock_dispatch_paths: frozenset[str] = frozenset()
        self._room_news: RoomNewsBinding | None = None
        self._news_dispatch_paths: frozenset[str] = frozenset()
        self._pending: dict[str, asyncio.Event] = {}
        self._committed: set[str] = set()

    def bind_graph(self, graph: Any, *, memory_sources: Sequence[str] | None = None) -> None:
        self._memory_sources = frozenset(memory_sources or ())
        self._nodes.update(graph.nodes)
        self._channels.update(graph.channels)
        if self.policy.surface == "web_chat" and isinstance(graph.nodes, Mapping):
            bound = getattr(graph.nodes.get("tools"), "bound", None)
            self._web_tools = set(getattr(bound, "tools_by_name", {}))
        self._room_question = room_question_runtime_enabled(self.policy) and room_question_bound(
            graph
        )
        self._room_plan = room_question_runtime_enabled(self.policy) and room_plan_bound(graph)
        from app.agent_runtime.room_peer_tool import graph_peer_tool

        self._room_peer = (
            room_question_runtime_enabled(self.policy)
            and graph_peer_tool(graph, self.policy, self.thread_id, self.run_id) is not None
        )
        news = (
            room_news_bound(graph, self.policy, thread_id=self.thread_id, run_id=self.run_id)
            if room_question_runtime_enabled(self.policy)
            else None
        )
        self._room_news = None
        self._news_dispatch_paths = frozenset()
        if news is not None and news.tenant_id == str(self.policy.tenant_id):
            from app.conversation_gate.room_news_approval import news_approval_checkpoint_enabled

            if news_approval_checkpoint_enabled(graph, self.policy):
                self._room_news = news
                self._news_dispatch_paths = _approval_dispatch_paths(
                    graph, {"GuardedApprovalMiddleware.after_model"}
                )
        approval_nodes = (
            {
                "GuardedApprovalMiddleware.after_model",
                "HumanInTheLoopMiddleware.after_model",
            }.intersection(graph.nodes)
            if clock_checkpoint_enabled(graph, self.policy)
            else set()
        )
        self._clock_paths = frozenset(f"~__pregel_pull, {node}" for node in approval_nodes)
        self._clock_dispatch_paths = _approval_dispatch_paths(graph, approval_nodes)
        if (
            self._web_tools
            or self._room_question
            or self._room_peer
            or self._room_plan
            or self._clock_paths
            or self._room_news
        ):
            self._channels.update({INTERRUPT, RESUME})
            self._nodes.add(INTERRUPT)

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

    async def _messages(self, values: Any, *, history: bool = False) -> Any:
        if (
            self.policy.surface == "web_chat"
            and type(values) is Overwrite
            and type(values.value) is list
        ):
            return Overwrite(await self._messages(values.value, history=True))
        if not isinstance(values, (list, tuple)):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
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
            if self.policy.surface == "room_text":
                if isinstance(item, AIMessage):
                    names = [call.get("name") for call in item.tool_calls]
                elif isinstance(item, ToolMessage):
                    names = [item.name]
                else:
                    names = []
                for name in names:
                    _require(
                        (name == "ask_user" and self._room_question)
                        or (name == "current_datetime" and bool(self._clock_paths))
                        or (name == ROOM_PEER_TOOL and self._room_peer)
                        or (name == ROOM_PLAN_TOOL and self._room_plan)
                        or (name == ROOM_NEWS_TOOL and self._room_news is not None)
                    )
            direction = "egress" if isinstance(item, (AIMessage, ToolMessage)) else "ingress"
            project = safe_history_message if history else safe_message
            messages.append(await project(self.policy, item, direction=direction))
        return messages

    async def _value(
        self, key: str, value: Any, *, history: bool = False, task_id: str | None = None
    ) -> Any:
        _require(key in self._channels)
        snapshot = isinstance(value, _DeltaSnapshot)
        if snapshot:
            value = value.value
        if key == "messages":
            safe = await self._messages(value, history=history or snapshot)
        elif key == "__start__" and isinstance(value, dict) and value.keys() == {"messages"}:
            safe = {"messages": await self._messages(value["messages"])}
        elif (
            self.policy.surface == "web_chat"
            and key
            in {"skills_metadata", "skills_load_errors", "pinned_skills", "_skill_tools_disclosed"}
            and value is not None
        ):
            from app.conversation_gate.web_content import checked_json

            disclosure = key == "_skill_tools_disclosed"
            _require(isinstance(value, dict if disclosure else list))
            _bounded(value)
            safe = await checked_json(self.policy, value, direction="ingress")
            if disclosure:
                _require(safe == value and all(isinstance(name, str) for name in value.values()))
        elif key == "memory_contents":
            _require(type(value) is dict and value.keys() <= self._memory_sources)
            _bounded(value)
            safe = {}
            for path, content in value.items():
                _require(isinstance(content, str))
                _require(await checked_message_text(self.policy, path, direction="ingress") == path)
                safe[path] = await checked_message_text(self.policy, content, direction="ingress")
        elif (
            self._web_tools
            and key in (INTERRUPT, RESUME, TASKS, "hitl_edited_tool_calls", "todos", "files")
            and value is not None
        ):
            safe = await checked_web_channel(self.policy, key, value, self._web_tools)
        elif self.policy.surface == "room_text" and peer_channel(key, value):
            _require(self._room_peer)
            safe = await checked_peer_channel(self.policy, key, value, task_id)
        elif self.policy.surface == "room_text" and plan_channel(key, value):
            _require(self._room_plan)
            safe = await checked_plan_channel(self.policy, value)
        elif self.policy.surface == "room_text" and news_channel_kind(key, value):
            if self._room_news is None:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            safe = await checked_news_channel(
                self.policy, key, value, self._room_news, task_id=task_id
            )
        elif self.policy.surface == "room_text" and clock_channel_kind(key, value):
            _require(
                bool(self._clock_paths)
                or (self._room_news is not None and key in (RESUME, "hitl_edited_tool_calls"))
            )
            safe = await checked_clock_channel(self.policy, key, value)
        elif key in (INTERRUPT, RESUME) or (key == TASKS and value is not None and value != []):
            _require(self._room_question)
            safe = await checked_question_channel(self.policy, key, value)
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

    def _versions(self, versions: ChannelVersions, *, bumps: bool = False) -> ChannelVersions:
        if bumps:
            # Snapshot-only bumps use node|channel and node:channel as version keys.
            _require(self.policy.surface == "web_chat")
            _bounded(versions)
            for key in versions:
                pair = re.split(r"[|:]", key, maxsplit=1)
                _require(len(pair) == 2 and pair[0] in self._nodes and pair[1] == "messages")
        else:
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
        # LangGraph records a DeltaChannel version bump when an edit replaces history.
        allowed = (
            self._nodes | {"__snapshot_bumps__"}
            if self.policy.surface == "web_chat"
            else self._nodes
        )
        _require(seen.keys() <= allowed)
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
            versions_seen={
                k: self._versions(v, bumps=k == "__snapshot_bumps__") for k, v in seen.items()
            },
            updated_channels=updated,
        )

    async def _writes(self, writes: Sequence[PendingWrite]) -> list[PendingWrite]:
        _bounded(writes)
        return [
            (_uuid(task), key, await self._value(key, value, history=True, task_id=task))
            for task, key, value in writes
        ]

    async def _tuple(self, saved: CheckpointTuple) -> CheckpointTuple:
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
        filter: dict[str, Any] | None = None,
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
                bool(self._web_tools)
                and re.fullmatch(r"~__pregel_push, [0-9]{10}, [0-9]{10}", task_path) is not None
            )
            or (task_path == QUESTION_TASK_PATH and INTERRUPT in self._channels)
            or (
                task_path.startswith("~__pregel_pull, ")
                and task_path.removeprefix("~__pregel_pull, ") in self._nodes
            )
        )
        _bounded(writes)
        for key, value in writes:
            if key == "messages" and self._room_news is not None:
                check_news_result_source(value, task_path, self._room_news)
            kind = news_channel_kind(key, value) if self.policy.surface == "room_text" else None
            if kind is not None:
                if self._room_news is None:
                    raise GateRejected(GateReason.UNSUPPORTED_FIELD)
                if kind == "connection":
                    _require(task_path == self._room_news.guard_path)
                elif kind == "approval":
                    _require(task_path == NEWS_APPROVAL_PATH)
                else:
                    _require(task_path in self._news_dispatch_paths)
            elif self.policy.surface == "room_text" and clock_channel_kind(key, value):
                paths = self._clock_dispatch_paths if key == TASKS else self._clock_paths
                _require(
                    (
                        task_path in paths
                        and (self._room_news is None or task_path != self._room_news.guard_path)
                    )
                    or (
                        self._room_news is not None
                        and key in (RESUME, "hitl_edited_tool_calls")
                        and task_path == NEWS_APPROVAL_PATH
                    )
                )
            elif self.policy.surface == "room_text" and peer_channel(key, value):
                _require(self._room_peer and (key == TASKS or task_path == QUESTION_TASK_PATH))
            elif not self._web_tools and key in (INTERRUPT, RESUME):
                _require(self._room_question and task_path == QUESTION_TASK_PATH)
        async with _inspection():
            safe = [(key, await self._value(key, value, task_id=task_id)) for key, value in writes]
        checkpoint_id = checked.get("configurable", {}).get("checkpoint_id", "")
        if pending := self._pending.get(checkpoint_id):
            await pending.wait()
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
