"""Protect ordinary chat state before either checkpoint blobs or task writes persist.

A team member's graph saves under the ``tools:<task id>`` namespace of the ``task`` call that
runs it. It passes the same checks against the names of the graphs bound with the root.
"""

from __future__ import annotations

import asyncio
import copy
import re
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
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

from app.agent_runtime.attachment_contract import MAX_DESCRIPTION_INPUT_CHARS
from app.approvals.file_changes import ASKS, FILES, FileApprovalStep
from app.approvals.step_names import APPROVAL_NODE, APPROVAL_NODES, HITL_SLOT
from app.chat_recovery.fence import current_run_fence
from app.conversation_gate.child_state import checked_child_receipt, child_namespace
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.history_ids import (
    checked_saved_id,
    checked_saved_reference,
    delegated_input_scope,
    saved_history_scope,
)
from app.conversation_gate.history_messages import safe_history_message
from app.conversation_gate.ingress import INSPECTION_TIMEOUT_SECONDS
from app.conversation_gate.message_tools import check_reference_ids
from app.conversation_gate.model_messages import safe_message
from app.conversation_gate.policy import GatePolicy, saved_content_policy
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
from app.conversation_gate.tool_repair import repair_write
from app.conversation_gate.web_content import checked_web_channel
from app.schemas.conversation_graph_input import (
    CHILD_RECEIPTS_CHANNEL,
    LEFT_OUT_FILES_CHANNEL,
    STEER_INPUT_MARKER,
    STEER_POSITION,
    STEER_RECEIPTS_CHANNEL,
    public_steer_metadata,
)

_MAX_ITEMS = 512
_PROGRESS_BYTES = 256 * 1024
_MAX_INSPECTION_WINDOWS = 4
_TOOL_WORKING_STATE = {
    "files",
    "todos",
    "_blob_payloads",
    "skill_plans",
    "tool_search_loaded",
    FILES,
    ASKS,
}
_MEMORY_NODE = "MemoryMiddleware.before_agent"
_CHILD_CALL = "lc_subagent_tool_call_id"
_TODO_NODE = "TodoListMiddleware.after_model"
_UNATTENDED_NODES = {f"{FileApprovalStep.__name__}.before_agent"}
_TEAM_CHAT_NODES = {
    "TeamModelMiddleware.after_model",
    *APPROVAL_NODES,
    f"{HITL_SLOT}.before_model",
    _TODO_NODE,
}


def _require(condition: bool) -> None:
    if not condition:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)


def _bounded(items: Any) -> None:
    if len(items) > _MAX_ITEMS:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)


async def _checked_skill_refs(policy: GatePolicy, value: Any) -> dict[str, list[str]]:
    """Keep run-bound IDs. PlannedApproval reauthorizes and verifies the DB plan."""
    if type(value) is not dict:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    await check_reference_ids(policy, value)
    checked: dict[str, list[str]] = {}
    for call_id, ref in value.items():
        if type(ref) is not list or len(ref) != 2:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        plan_id, digest = ref
        _require(type(plan_id) is str and UUID(_uuid(plan_id)).version == 4)
        _require(type(digest) is str and re.fullmatch("[0-9a-f]{64}", digest) is not None)
        checked[call_id] = [plan_id, digest]
    return checked


def _checked_steer_receipt(value: Any, run_id: str | None) -> dict[str, Any]:
    _require(type(value) is dict and value.keys() == {"run_id", "ids", "staged"})
    _require(_uuid(value["run_id"]) == run_id)
    ids, staged = value["ids"], value["staged"]
    if type(ids) is not list or type(staged) is not dict:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    _bounded(ids)
    _bounded(staged)
    applied = [_uuid(raw) for raw in ids]
    _require(len(set(applied)) == len(applied) and not set(applied).intersection(staged))
    _require(
        all(
            type(digest) is str and re.fullmatch("[0-9a-f]{64}", digest) is not None
            for digest in staged.values()
        )
    )
    return {
        "run_id": run_id,
        "ids": applied,
        "staged": {_uuid(key): digest for key, digest in staged.items()},
    }


def _count(value: Any, end: int) -> bool:
    return type(value) is int and 0 <= value < end


async def _checked_left_out(policy: GatePolicy, value: Any) -> dict[str, str | list[int]]:
    if type(value) is not dict:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    _bounded(value)
    checked: dict[str, str | list[int]] = {}
    for place, why in value.items():
        _require(type(place) is str)
        message, colon, file = place.rpartition(":")
        _require(bool(colon and message) and (not file or _uuid(file) == file))
        _require(
            (why == "unread" and not file)
            or (type(why) is list and len(why) == 2)
            and _count(why[0], 2**31)
            and _count(why[1], MAX_DESCRIPTION_INPUT_CHARS)
        )
        _require(await checked_saved_reference(policy, message, direction="ingress") == message)
        checked[place] = why
    return checked


def _uuid(value: Any) -> str:
    try:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError
    except ValueError:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    return value


def _approval_dispatch_paths(graph: Any, approval_nodes: Collection[str]) -> frozenset[str]:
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
    saved: CheckpointTuple,
    nodes: set[str],
    channels: set[str],
    *,
    web_chat: bool,
    skill_resume: bool = False,
) -> tuple[Checkpoint, list[PendingWrite]]:
    """The checkpoint without what only the previous run's graph used.

    A chat with team members moves between the prepared and the ordinary graph, and each has
    steps the other may not have. So has a scheduled or API run whose conversation goes on as a
    chat. Those are left out, except one that is waiting for a person:
    it is kept, so a graph without it refuses to start. A chat whose files were all removed has
    no step that reads their places.
    """
    omitted = _TOOL_WORKING_STATE | {
        "memory_contents",
        "_summarization_event",
        "_summarization_session_id",
        STEER_RECEIPTS_CHANNEL,
        CHILD_RECEIPTS_CHANNEL,
    }
    if skill_resume:
        omitted.discard("skill_plans")
    if LEFT_OUT_FILES_CHANNEL not in channels:
        omitted.add(LEFT_OUT_FILES_CHANNEL)
    checkpoint = saved.checkpoint.copy()
    retired = {_MEMORY_NODE} - nodes
    left_out = _UNATTENDED_NODES | _TEAM_CHAT_NODES if web_chat else _UNATTENDED_NODES
    retired |= {
        node for node in left_out - nodes if f"branch:to:{node}" not in checkpoint["channel_values"]
    }
    omitted |= {f"branch:to:{node}" for node in retired}
    checkpoint["channel_values"] = {
        k: v for k, v in checkpoint["channel_values"].items() if k not in omitted
    }
    checkpoint["channel_versions"] = {
        k: v for k, v in checkpoint["channel_versions"].items() if k not in omitted
    }
    checkpoint["versions_seen"] = {
        node: {k: v for k, v in seen.items() if k not in omitted}
        for node, seen in checkpoint["versions_seen"].items()
        if node not in retired
    }
    if (updated := checkpoint.get("updated_channels")) is not None:
        checkpoint["updated_channels"] = [key for key in updated if key not in omitted]
    return checkpoint, [item for item in saved.pending_writes or [] if item[1] not in omitted]


@dataclass(slots=True)
class _InspectionBudget:
    """Renew the short deadline only after a verified volume of local web history."""

    deadline: asyncio.Timeout
    hard_stop: float
    verified_bytes: int = 0

    def check(self) -> float:
        now = asyncio.get_running_loop().time()
        stop = self.deadline.when()
        if stop is not None and now >= stop:
            raise TimeoutError
        return now

    def verified(self, content: str) -> None:
        self.verified_bytes += len(content.encode())
        if self.verified_bytes >= _PROGRESS_BYTES:
            self.verified_bytes %= _PROGRESS_BYTES
            self.deadline.reschedule(min(self.check() + INSPECTION_TIMEOUT_SECONDS, self.hard_stop))


@asynccontextmanager
async def _inspection() -> AsyncIterator[_InspectionBudget]:
    start = asyncio.get_running_loop().time()
    try:
        async with asyncio.timeout_at(start + INSPECTION_TIMEOUT_SECONDS) as deadline:
            budget = _InspectionBudget(
                deadline, start + _MAX_INSPECTION_WINDOWS * INSPECTION_TIMEOUT_SECONDS
            )
            yield budget
            budget.check()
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
        nested: bool = False,
    ) -> None:
        super().__init__(serde=upstream.serde)
        self.upstream = upstream
        self.policy = policy
        self._saved = saved_content_policy(policy)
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
        self._nested = nested
        self._children: ProtectedCheckpointSaver | None = (
            None
            if nested or policy.surface != "web_chat"
            else ProtectedCheckpointSaver(
                upstream, policy, thread_id=thread_id, run_id=run_id, nested=True
            )
        )

    def bind_children(self, graph: Any) -> None:
        """The names of every team member's graph below ``graph``."""
        from app.agent_runtime.deepagents_private import compiled_subagents

        for child in compiled_subagents(graph):
            self._nodes.update(child.nodes)
            self._channels.update(child.channels, {INTERRUPT, RESUME})
            self._nodes.add(INTERRUPT)
            tools = getattr(child.nodes.get("tools"), "bound", None)
            self._web_tools.update(getattr(tools, "tools_by_name", {}))
            self.bind_children(child)

    def _at(self, config: RunnableConfig | None) -> ProtectedCheckpointSaver:
        """The saver for the graph this configuration names. Without a bound child, the root."""
        nested = (config or {}).get("configurable", {}).get("checkpoint_ns")
        return self._children if nested and self._children and self._children.bound else self

    @property
    def bound(self) -> bool:
        return self._nodes != {"__input__"}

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
                self._news_dispatch_paths = _approval_dispatch_paths(graph, {APPROVAL_NODE})
        approval_nodes = (
            APPROVAL_NODES.intersection(graph.nodes)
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
        if self._children is not None:
            self._children.bind_children(graph)

    def with_allowlist(
        self, extra_allowlist: Collection[tuple[str, ...]]
    ) -> ProtectedCheckpointSaver:
        upstream = self.upstream.with_allowlist(extra_allowlist)
        if upstream is self.upstream:
            return self
        clone = copy.copy(self)
        clone.upstream = upstream
        clone.serde = upstream.serde
        if self._children is not None:
            children = self._children.with_allowlist(extra_allowlist)
            clone._children = children  # noqa: SLF001 - same-class clone
        return clone

    @property
    def config_specs(self) -> list:
        return self.upstream.config_specs

    def get_next_version(self, current: Any, channel: None) -> Any:
        return self.upstream.get_next_version(current, channel)

    def _namespace(self, value: Any) -> str:
        if not self._nested:
            _require(not value)
            return ""
        if not isinstance(value, str):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        return "|".join(child_namespace(value.split("|")))

    def _config(self, config: RunnableConfig) -> RunnableConfig:
        values = config.get("configurable", {})
        _require(values.get("thread_id") == self.thread_id)
        identity = {
            "thread_id": self.thread_id,
            "checkpoint_ns": self._namespace(values.get("checkpoint_ns")),
        }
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

    def _before(self, before: RunnableConfig, listed: RunnableConfig) -> RunnableConfig:
        """LangGraph's replay names only a checkpoint ID: it bounds the place that is listed."""
        bound = before.get("configurable", {})
        if bound.keys() == {"checkpoint_id"}:
            bound = {**listed.get("configurable", {}), **bound}
        return self._config({"configurable": bound})

    async def _metadata(
        self, meta: CheckpointMetadata, *, previous_run: bool = False
    ) -> CheckpointMetadata:
        """``previous_run`` drops the counters of the working state that
        ``_previous_run_state`` drops, where this run's graph has no such channel."""
        result: dict[str, Any] = {}
        if "source" in meta:
            _require(meta["source"] in ("input", "loop", "fork", "update"))
            result["source"] = meta["source"]
        if "step" in meta:
            _require(type(meta["step"]) is int)
            result["step"] = meta["step"]
        if "parents" in meta:
            parents = meta["parents"]
            _require(type(parents) is dict and (self._nested or not parents))
            result["parents"] = {
                self._namespace(name) if name else "": _uuid(parent)
                for name, parent in parents.items()
            }
        extras = cast(dict[str, Any], meta)
        if "moldy_tenant_id" in extras:
            _require(extras["moldy_tenant_id"] == str(self.policy.tenant_id))
        for key in ("run_id", "moldy_run_id", "moldy_tenant_id"):
            if key in extras:
                result[key] = _uuid(extras[key])
        if self._nested and (call_id := extras.get(_CHILD_CALL)) is not None:
            await check_reference_ids(self.policy, {call_id: None})
            result[_CHILD_CALL] = call_id
        if "counters_since_delta_snapshot" in meta:
            retired = _TOOL_WORKING_STATE - self._channels if previous_run else frozenset()
            counts = {
                key: pair
                for key, pair in meta["counters_since_delta_snapshot"].items()
                if key not in retired
            }
            _require(counts.keys() <= self._channels)
            for pair in counts.values():
                _require(len(pair) == 2 and all(type(n) is int and n >= 0 for n in pair))
            result["counters_since_delta_snapshot"] = counts
        return cast(CheckpointMetadata, result)

    async def _messages(
        self,
        values: Any,
        budget: _InspectionBudget,
        policy: GatePolicy,
        *,
        history: bool = False,
    ) -> Any:
        if (
            self.policy.surface == "web_chat"
            and type(values) is Overwrite
            and type(values.value) is list
        ):
            return Overwrite(await self._messages(values.value, budget, policy, history=True))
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
            with delegated_input_scope(self._nested), saved_history_scope(history):
                checked = await project(policy, item, direction=direction)
            if self.policy.surface == "web_chat" and public_steer_metadata(item.response_metadata):
                position = item.response_metadata[STEER_POSITION]
                previous = position["message_id"]
                if previous is not None:
                    _require(0 < len(previous) <= 255)
                    await checked_saved_id(self.policy, previous, direction="ingress", tool=True)
                _require(position["offset"] < 2**53)
                checked.response_metadata.update(
                    {
                        STEER_INPUT_MARKER: True,
                        STEER_POSITION: dict(position),
                    }
                )
            if (
                self.policy.surface == "web_chat"
                and self.policy.required_detector == "common"
                and isinstance(checked.content, str)
            ):
                budget.verified(checked.content)
            messages.append(checked)
        return messages

    async def _value(
        self,
        key: str,
        value: Any,
        budget: _InspectionBudget,
        *,
        history: bool = False,
        task_id: str | None = None,
    ) -> Any:
        """``history`` is only for reading: what this run writes keeps every block."""
        _require(key in self._channels)
        policy = self._saved if history else self.policy
        snapshot = isinstance(value, _DeltaSnapshot)
        if snapshot:
            value = value.value
        if key == "messages":
            safe = await self._messages(value, budget, policy, history=history or snapshot)
        elif key == STEER_RECEIPTS_CHANNEL and policy.surface == "web_chat" and value is not None:
            safe = _checked_steer_receipt(value, self.run_id)
        elif key == LEFT_OUT_FILES_CHANNEL and policy.surface == "web_chat" and value is not None:
            safe = await _checked_left_out(policy, value)
        elif key == "__start__" and isinstance(value, dict) and value.keys() == {"messages"}:
            safe = {"messages": await self._messages(value["messages"], budget, policy)}
        elif key == "__start__" and self._nested and isinstance(value, dict):
            safe = {
                name: await self._value(name, item, budget, history=history)
                for name, item in value.items()
            }
        elif key == CHILD_RECEIPTS_CHANNEL and self._nested and value is not None:
            safe = await checked_child_receipt(policy, value, self.run_id)
        elif (
            policy.surface == "web_chat"
            and key
            in {"skills_metadata", "skills_load_errors", "pinned_skills", "_skill_tools_disclosed"}
            and value is not None
        ):
            from app.conversation_gate.web_content import checked_json

            disclosure = key == "_skill_tools_disclosed"
            _require(isinstance(value, dict if disclosure else list))
            _bounded(value)
            safe = await checked_json(policy, value, direction="ingress", own_chat=True)
            if disclosure:
                _require(safe == value and all(isinstance(name, str) for name in value.values()))
        elif key == "memory_contents":
            _require(type(value) is dict and value.keys() <= self._memory_sources)
            _bounded(value)
            safe = {}
            for path, content in value.items():
                _require(isinstance(content, str))
                _require(await checked_message_text(policy, path, direction="ingress") == path)
                safe[path] = await checked_message_text(policy, content, direction="ingress")
        elif key == "skill_plans" and value is not None:
            _require(policy.surface == "web_chat" and self.run_id is not None)
            _require(bool(self._web_tools & {"execute_in_skill", "export_saved_pdf"}))
            _require(bool(self._nodes & {"PrepareSkills.after_model", APPROVAL_NODE}))
            safe = await _checked_skill_refs(policy, value)
        elif (
            self._web_tools
            and key in (INTERRUPT, RESUME, TASKS, "hitl_edited_tool_calls", "todos", "files")
            and value is not None
        ):
            safe = await checked_web_channel(policy, key, value, self._web_tools)
        elif policy.surface == "room_text" and peer_channel(key, value):
            _require(self._room_peer)
            safe = await checked_peer_channel(policy, key, value, task_id)
        elif policy.surface == "room_text" and plan_channel(key, value):
            _require(self._room_plan)
            safe = await checked_plan_channel(policy, value)
        elif policy.surface == "room_text" and news_channel_kind(key, value):
            if self._room_news is None:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            safe = await checked_news_channel(policy, key, value, self._room_news, task_id=task_id)
        elif policy.surface == "room_text" and clock_channel_kind(key, value):
            _require(
                bool(self._clock_paths)
                or (self._room_news is not None and key in (RESUME, "hitl_edited_tool_calls"))
            )
            safe = await checked_clock_channel(policy, key, value)
        elif key in (INTERRUPT, RESUME) or (key == TASKS and value is not None and value != []):
            _require(self._room_question)
            safe = await checked_question_channel(policy, key, value)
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

    async def _checkpoint(
        self, checkpoint: Checkpoint, budget: _InspectionBudget, *, history: bool = False
    ) -> Checkpoint:
        _uuid(checkpoint["id"])
        _require(type(checkpoint["v"]) is int and not checkpoint.get("pending_sends"))
        try:
            datetime.fromisoformat(checkpoint["ts"])
            _require(re.fullmatch(r"[0-9T:.+Z-]+", checkpoint["ts"]) is not None)
        except (TypeError, ValueError):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
        seen = checkpoint["versions_seen"]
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
                k: await self._value(k, v, budget, history=history)
                for k, v in checkpoint["channel_values"].items()
            },
            channel_versions=self._versions(checkpoint["channel_versions"]),
            versions_seen={
                k: self._versions(v, bumps=k == "__snapshot_bumps__") for k, v in seen.items()
            },
            updated_channels=updated,
        )

    async def _writes(
        self, writes: Sequence[PendingWrite], budget: _InspectionBudget
    ) -> list[PendingWrite]:
        _bounded(writes)
        return [
            (_uuid(task), key, await self._value(key, value, budget, history=True, task_id=task))
            for task, key, value in writes
        ]

    async def _tuple(self, saved: CheckpointTuple) -> CheckpointTuple:
        checkpoint: Checkpoint = saved.checkpoint
        pending = saved.pending_writes or []
        previous_run = (
            self.run_id is None
            or cast(dict[str, Any], saved.metadata).get("moldy_run_id") != self.run_id
        )
        metadata = await self._metadata(saved.metadata, previous_run=previous_run)
        if previous_run:
            fence = current_run_fence()
            skill_resume = (
                self.policy.surface == "web_chat"
                and fence is not None
                and fence.chat_resume
                and fence.contract_version == 1
                and fence.skill_policy_mode == "enforce"
                and fence.tenant.tenant_id == self.policy.tenant_id
                and str(fence.conversation_id) == self.thread_id
                and str(fence.run_id) == self.run_id
                and fence.resume_parent is not None
                and str(fence.resume_parent) == metadata.get("moldy_run_id")
            )
            checkpoint, pending = _previous_run_state(
                saved,
                self._nodes,
                self._channels,
                web_chat=self.policy.surface == "web_chat",
                skill_resume=skill_resume,
            )
        async with _inspection() as budget:
            safe = saved._replace(
                checkpoint=await self._checkpoint(checkpoint, budget, history=True),
                metadata=metadata,
                pending_writes=await self._writes(pending, budget),
            )
        self._committed.add(safe.checkpoint["id"])
        return safe

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        if (at := self._at(config)) is not self:
            return await at.aget_tuple(config)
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
        if (at := self._at(config)) is not self:
            async for saved in at.alist(config, filter=filter, before=before, limit=limit):
                yield saved
            return
        checked = self._config(config or {})
        if before:
            before = self._before(before, checked)
        async for saved in self.upstream.alist(checked, filter=filter, before=before, limit=limit):
            yield await self._tuple(saved)

    async def aget_delta_channel_history(
        self, *, config: RunnableConfig, channels: Sequence[str]
    ) -> Mapping[str, DeltaChannelHistory]:
        if (at := self._at(config)) is not self:
            return await at.aget_delta_channel_history(config=config, channels=channels)
        _require(set(channels) <= self._channels)
        rows = await self.upstream.aget_delta_channel_history(
            config=self._config(config), channels=channels
        )
        result: dict[str, DeltaChannelHistory] = {}
        async with _inspection() as budget:
            for key, row in rows.items():
                entry: DeltaChannelHistory = {"writes": await self._writes(row["writes"], budget)}
                if "seed" in row:
                    entry["seed"] = await self._value(key, row["seed"], budget, history=True)
                result[key] = entry
        return result

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        if (at := self._at(config)) is not self:
            return await at.aput(config, checkpoint, metadata, new_versions)
        checked = self._config(config)
        checkpoint_id = _uuid(checkpoint["id"])
        _require(checkpoint_id not in self._pending)
        done = self._pending[checkpoint_id] = asyncio.Event()
        try:
            async with _inspection() as budget:
                safe = await self._checkpoint(checkpoint, budget)
            if call_id := (config.get("metadata") or {}).get(_CHILD_CALL):
                metadata = cast(CheckpointMetadata, {**metadata, _CHILD_CALL: call_id})
            owned = cast(dict[str, Any], await self._metadata(metadata))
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
        if (at := self._at(config)) is not self:
            await at.aput_writes(config, writes, task_id, task_path)
            return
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
        if self.policy.surface == "web_chat":
            writes = [(k, repair_write(task_path, k, v)) for k, v in writes]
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
        async with _inspection() as budget:
            safe = [
                (key, await self._value(key, value, budget, task_id=task_id))
                for key, value in writes
            ]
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
