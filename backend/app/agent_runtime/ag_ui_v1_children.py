"""Public identities and lifetimes for nested work within one AG-UI stream."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from ag_ui.core import (
    BaseEvent,
    SubagentErrorEvent,
    SubagentFinishedEvent,
    SubagentStartedEvent,
    ToolCallResultEvent,
)
from ag_ui.core.events import SubagentFinishedSuspendedOutcome

from app.agent_runtime.ag_ui_visibility import ChildVisibility
from app.agent_runtime.protocol_events import StoredProtocolEvent
from app.tools.keys import DELEGATION_TOOL

Namespace = tuple[str, ...]


class ProjectionChildStateUnknown(ValueError):
    """An announced child has no confirmed outcome for this physical run."""


def public_subagent_id(thread_id: str, namespace: Namespace) -> str:
    """A checkpoint namespace identifies an invocation, including across a resume."""
    if not namespace:
        raise ValueError("the parent has no subagent id")
    identity = json.dumps([thread_id, *namespace], ensure_ascii=False, separators=(",", ":"))
    return "child-" + hashlib.sha256(identity.encode()).hexdigest()


def journal_namespace(value: object) -> Namespace | None:
    if not isinstance(value, (list, tuple)) or not all(isinstance(s, str) and s for s in value):
        return None
    return tuple(value)


def public_journal_namespace(event: StoredProtocolEvent) -> Namespace | None:
    namespace = journal_namespace(event["namespace"])
    if namespace is None:
        return None
    method = event["method"]
    data = event["data"]
    if method not in {"lifecycle", "subagents", "subgraphs"}:
        return namespace
    if not isinstance(data, Mapping):
        return None
    for field in ("namespace", "path"):
        if field in data:
            declared = journal_namespace(data[field])
            if declared is None or (namespace and declared != namespace):
                return None
            namespace = declared
    if method != "lifecycle" and not namespace:
        return None
    return namespace


def parent_call(data: Mapping[str, Any]) -> str | None:
    cause = data.get("cause")
    if isinstance(cause, Mapping) and cause.get("type") == "toolCall":
        call = cause.get("tool_call_id")
    else:
        call = data.get("tool_call_id")
    return call if isinstance(call, str) and call else None


class PublicChildren:
    def __init__(self, thread_id: str, visibility: ChildVisibility) -> None:
        self.thread_id = thread_id
        self.visibility = visibility
        self.active: dict[Namespace, str] = {}
        self.finished: set[Namespace] = set()
        self._task_handles: dict[str, str] = {}
        self._dispatch_children: dict[str, set[Namespace]] = {}
        self._returned: dict[str, str] = {}
        self._paused: set[Namespace] = set()

    @property
    def task_handles(self) -> dict[str, str]:
        return self._task_handles.copy()

    def allow_tool(self, name: str | None, tool_id: str) -> bool:
        if self.visibility.allow_legacy_details:
            return True
        if not name or name == DELEGATION_TOOL:
            return tool_id in self.visibility.tool_call_ids
        return True

    def allow_scoped_tool(self, name: str | None, tool_id: str, owner: str | None) -> bool:
        if self.visibility.allow_legacy_details or (name and name != DELEGATION_TOOL):
            return True
        matches = [
            ns
            for call_id, ns, _ in self.visibility.bindings
            if call_id == tool_id and ns in self.visibility.namespaces and ns
        ]
        historical = {
            ns
            for call_id, ns in self.visibility.historical_bindings
            if call_id == tool_id and ns in self.visibility.namespaces and ns
        }
        scopes = set(matches) | historical
        if len(matches) > 1 or len(scopes) != 1:
            return False
        child = next(iter(scopes))
        parent = next(
            (
                child[:n]
                for n in range(len(child) - 1, 0, -1)
                if child[:n] in self.visibility.namespaces
            ),
            (),
        )
        return self.owner(parent) == owner

    def historical_only(self, namespace: Namespace) -> bool:
        if self.visibility.allow_legacy_details or not namespace:
            return False
        return any(ns == namespace for _, ns in self.visibility.historical_bindings) and not any(
            ns == namespace for _, ns, _ in self.visibility.bindings
        )

    def visible(self, namespace: Namespace) -> bool:
        if not namespace or self.visibility.allow_legacy_details:
            return True
        return namespace in self.visibility.namespaces

    def owner(self, namespace: Namespace) -> str | None:
        if not namespace:
            return None
        return public_subagent_id(self.thread_id, namespace)

    def start(
        self,
        namespace: Namespace,
        data: Mapping[str, Any],
        *,
        tool_id: Callable[[str | None, str | None], str | None],
        tool_message: Callable[[str | None, str | None], str | None],
    ) -> list[BaseEvent]:
        if not namespace or namespace in self.active or namespace in self.finished:
            return []
        cause = parent_call(data)
        if not self.visible(namespace):
            return []
        parent = self.parent(namespace)
        owner = public_subagent_id(self.thread_id, namespace)
        public_call = tool_id(parent, cause) if cause else None
        if public_call and cause:
            matches = {
                task_id
                for call_id, ns, task_id in self.visibility.bindings
                if call_id == cause and ns == namespace
            }
            if len(matches) == 1:
                self._task_handles[owner] = matches.pop()
            elif not (
                self.visibility.allow_legacy_details
                or (not matches and (cause, namespace) in self.visibility.historical_bindings)
            ):
                public_call = None
        name = data.get("graph_name") or data.get("agent_name") or data.get("name")
        self.active[namespace] = owner
        if public_call:
            self._dispatch_children.setdefault(public_call, set()).add(namespace)
        return [
            SubagentStartedEvent(
                subagent_run_id=owner,
                name=name[:160] if isinstance(name, str) and name else "subagent",
                parent_subagent_run_id=parent,
                parent_tool_call_id=public_call,
                parent_message_id=tool_message(parent, cause) if public_call else None,
            )
        ]

    def record_returns(self, frames: Sequence[BaseEvent]) -> None:
        for frame in frames:
            if not isinstance(frame, ToolCallResultEvent):
                continue
            metadata = (frame.metadata or {}).get("moldy")
            failed = isinstance(metadata, Mapping) and metadata.get("isError") is True
            # A tool result can precede discovery. Join only unambiguous public
            # issuances after the complete journal prefix has been observed.
            self._returned[frame.tool_call_id] = "failed" if failed else "completed"

    def record_pause(self, namespace: Namespace) -> None:
        self._paused.add(namespace)

    def managed(self, namespace: Namespace) -> bool:
        bindings = {
            (call, task_id)
            for call, scope, task_id in self.visibility.bindings
            if scope == namespace and call in self.visibility.tool_call_ids
        }
        return len(bindings) == 1 and namespace in self.visibility.namespaces

    def terminal_statuses(
        self,
        scopes: set[Namespace],
        awaiting: set[Namespace],
        managed: Mapping[Namespace, str],
        parent_status: str,
    ) -> dict[Namespace, str]:
        """Reconcile parent termination with the fate of each actual dispatch."""
        resolved: dict[Namespace, str] = {}
        returned = {
            next(iter(children)): self._returned[call]
            for call, children in self._dispatch_children.items()
            if len(children) == 1 and call in self._returned
        }
        for ns in scopes:
            durable = managed.get(ns) if self.managed(ns) else None
            if durable not in ("completed", "failed", "cancelled", "canceled"):
                durable = None
            if any(child[: len(ns)] == ns for child in awaiting):
                resolved[ns] = "interrupted"
            elif status := durable or returned.get(ns):
                resolved[ns] = status
            elif parent_status in {"failed", "stale", "cancelled", "canceled"}:
                resolved[ns] = parent_status
            elif parent_status == "interrupted" and ns in self._paused:
                resolved[ns] = "interrupted"
        return resolved

    def parent(self, namespace: Namespace) -> str | None:
        for n in range(len(namespace) - 1, 0, -1):
            if namespace[:n] in self.active:
                return self.active[namespace[:n]]
        return None

    def end(
        self,
        namespace: Namespace,
        status: str,
        *,
        close_entities: Callable[[str | None], list[BaseEvent]],
        interrupt_ids: Callable[[str], Sequence[str]],
        statuses: Mapping[Namespace, str] | None = None,
    ) -> list[BaseEvent]:
        events: list[BaseEvent] = []
        subtree = sorted(
            (ns for ns in self.active if ns[: len(namespace)] == namespace),
            key=len,
            reverse=True,
        )
        for ns in subtree:
            if statuses is not None and ns not in statuses:
                continue
            child_status = statuses[ns] if statuses is not None else status
            owner = self.active.pop(ns)
            self.finished.add(ns)
            events.extend(close_entities(owner))
            if child_status in {"failed", "stale"}:
                events.append(SubagentErrorEvent(subagent_run_id=owner, message="Subagent failed."))
                continue
            if child_status in {"canceled", "cancelled"}:
                events.append(
                    SubagentErrorEvent(
                        subagent_run_id=owner, message="Subagent cancelled.", code="CANCELLED"
                    )
                )
                continue
            outcome = None
            if child_status == "interrupted":
                ids = None if self.historical_only(ns) else list(interrupt_ids(owner))
                outcome = SubagentFinishedSuspendedOutcome(type="suspended", interrupt_ids=ids)
            events.append(SubagentFinishedEvent(subagent_run_id=owner, outcome=outcome))
        return events
