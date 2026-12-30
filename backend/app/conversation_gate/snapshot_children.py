"""Rebuild child records from the authorized snapshot's run, issuer and namespace bindings."""

from __future__ import annotations

import re
from collections import Counter, defaultdict, deque
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Protocol

from ag_ui.core import ActivityMessage, AssistantMessage, FunctionCall, ToolCall, ToolMessage

from app.agent_runtime.ag_ui_v1_activities import public_activity_message_id
from app.agent_runtime.ag_ui_v1_activity_payloads import canonical_uuid, public_usage
from app.agent_runtime.ag_ui_v1_issuance import public_tool_result_id
from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.agent_runtime.write_failure import saved_write_failure, write_metadata, write_notice
from app.conversation_gate.approval_ids import ApprovalIssuance
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.publication_children import CHILD_ID, TOOL_CALL_ID
from app.schemas.ag_ui_snapshot import (
    AgUiSnapshot,
    AgUiSnapshotMessageLink,
    PublicMessage,
    SnapshotSubagent,
)
from app.tools.keys import DELEGATION_TOOL


class CheckIdentifiers(Protocol):
    async def __call__(
        self, *values: str | None, runtime: bool = False, server: bool = False
    ) -> None: ...


@dataclass
class SnapshotChildren:
    subagents: list[SnapshotSubagent] = field(default_factory=list)
    messages: dict[str, PublicMessage] = field(default_factory=dict)
    links: dict[str, AgUiSnapshotMessageLink] = field(default_factory=dict)
    root_calls: dict[str, list[ToolCall]] = field(default_factory=dict)


type _Issuers = dict[tuple[str, str, str | None, str], tuple[str, str] | None]


def _bound_links(snapshot: AgUiSnapshot) -> dict[str, AgUiSnapshotMessageLink]:
    message_counts = Counter(m.id for m in snapshot.messages)
    link_counts = Counter(link.message_id for link in snapshot.message_links)
    return {
        link.message_id: link
        for link in snapshot.message_links
        if link_counts[link.message_id] == 1
        and message_counts[link.message_id] == 1
        and link.run_id
        and link.physical_run_id
    }


def _issued_calls(
    snapshot: AgUiSnapshot, links: dict[str, AgUiSnapshotMessageLink]
) -> tuple[_Issuers, dict[str, list[ToolCall]]]:
    issuers: _Issuers = {}
    calls: dict[str, list[ToolCall]] = defaultdict(list)
    for message in snapshot.messages:
        if not isinstance(message, AssistantMessage) or not message.tool_calls:
            continue
        link = links.get(message.id)
        if (
            not link
            or not link.run_id
            or not link.physical_run_id
            or link.subagent_run_id != message.subagent_run_id
        ):
            continue
        if not message.subagent_run_id and link.parent_tool_call_id:
            continue
        for call in message.tool_calls:
            if not TOOL_CALL_ID.fullmatch(call.id):
                continue
            key = (link.physical_run_id, link.run_id, message.subagent_run_id, call.id)
            name = DELEGATION_TOOL if call.function.name == DELEGATION_TOOL else "tool"
            issuers[key] = None if key in issuers else (message.id, name)
    for (_, _, _, call_id), issuer in issuers.items():
        if issuer:
            mid, name = issuer
            calls[mid].append(
                ToolCall(id=call_id, function=FunctionCall(name=name, arguments="{}"))
            )

    return issuers, calls


async def _authorized_children(
    snapshot: AgUiSnapshot,
    links: dict[str, AgUiSnapshotMessageLink],
    issuers: _Issuers,
    authorized_children: Collection[tuple[str, str]],
    identifiers: CheckIdentifiers,
) -> dict[str, SnapshotSubagent]:
    child_counts = Counter(child.subagent_run_id for child in snapshot.subagents)
    children_by_parent: dict[str | None, list[SnapshotSubagent]] = defaultdict(list)
    for child in snapshot.subagents:
        children_by_parent[child.parent_subagent_run_id].append(child)
    children: dict[str, SnapshotSubagent] = {}
    parents: deque[str | None] = deque([None])
    while parents:
        parent = parents.popleft()
        for child in children_by_parent[parent]:
            owner, call_id, mid = (
                child.subagent_run_id,
                child.parent_tool_call_id,
                child.parent_message_id,
            )
            physical, public = child.physical_run_id, child.run_id
            if not (
                physical
                and public
                and call_id
                and mid
                and (physical, owner) in authorized_children
                and child_counts[owner] == 1
                and CHILD_ID.fullmatch(owner)
                and issuers.get((physical, public, parent, call_id)) == (mid, DELEGATION_TOOL)
                and (
                    not parent
                    or children[parent].physical_run_id == physical
                    and children[parent].run_id == public
                )
            ):
                continue
            parent_link = links[mid]
            if parent and (
                parent_link.parent_tool_call_id != children[parent].parent_tool_call_id
                or parent_link.parent_message_id != children[parent].parent_message_id
            ):
                continue
            await identifiers(mid, runtime=True)
            await identifiers(physical, runtime=True, server=True)
            if public != physical:
                await identifiers(public)
            safe_child = SnapshotSubagent(
                subagent_run_id=owner,
                parent_tool_call_id=call_id,
                parent_message_id=mid,
                parent_subagent_run_id=parent,
                run_id=public,
                physical_run_id=physical,
                name="subagent",
                status=child.status,
            )
            children[owner] = safe_child
            parents.append(owner)

    return children


async def project_snapshot_children(
    snapshot: AgUiSnapshot,
    policy: GatePolicy,
    *,
    identifiers: CheckIdentifiers,
    unfinished_run_ids: Collection[str],
    root_message_id: Callable[[str], Awaitable[None]] | None = None,
    approved_resumes: Mapping[str, ApprovalIssuance] | None = None,
    authorized_children: Collection[tuple[str, str]] = (),
    sealed_messages: Mapping[tuple[str, str], str] | None = None,
) -> SnapshotChildren:
    """Keep visible child messages attached to an authorized run and issuing call."""
    result = SnapshotChildren()
    links = _bound_links(snapshot)
    issuers, calls = _issued_calls(snapshot, links)
    children = await _authorized_children(
        snapshot, links, issuers, authorized_children, identifiers
    )
    if policy.surface == "web_chat":
        for source in snapshot.subagents:
            child = children.get(source.subagent_run_id)
            if child is None or not (task := canonical_uuid(source.child_task_id)):
                continue
            await inspect_text(policy, task, identifier="scoped", direction="egress")
            child.child_task_id = task
            if source.name and re.fullmatch(r"agent_[0-9a-f]{8}", source.name):
                child.name = await inspect_text(
                    policy, source.name, identifier="runtime", direction="egress"
                )
            child.interrupt_ids = [
                slot.id
                for slot in snapshot.interrupts
                if slot.subagent_run_id == child.subagent_run_id and slot.id in source.interrupt_ids
            ]
    result.subagents.extend(children.values())

    for message in snapshot.messages:
        if not isinstance(message, AssistantMessage):
            continue
        link = links.get(message.id)
        if not link or message.subagent_run_id != link.subagent_run_id:
            continue
        safe_calls = calls.get(message.id)
        owner = message.subagent_run_id
        if owner is None:
            if safe_calls:
                if root_message_id:
                    await root_message_id(message.id)
                else:
                    await identifiers(message.id, runtime=True)
                await identifiers(link.physical_run_id, runtime=True, server=True)
                if link.run_id != link.physical_run_id:
                    await identifiers(link.run_id)
                if policy.surface == "web_chat":
                    from app.conversation_gate.publication_children import public_web_tool_name

                    names = {call.id: call.function.name for call in message.tool_calls or []}
                    for call in safe_calls:
                        call.function.name = await public_web_tool_name(policy, names.get(call.id))
                result.root_calls[message.id] = safe_calls
            continue
        child = children.get(owner)
        if not child or (
            link.physical_run_id,
            link.run_id,
            link.parent_tool_call_id,
            link.parent_message_id,
        ) != (
            child.physical_run_id,
            child.run_id,
            child.parent_tool_call_id,
            child.parent_message_id,
        ):
            continue
        content = None
        if message.content and (
            (child.status == "completed" and link.physical_run_id not in unfinished_run_ids)
            or (
                policy.surface == "web_chat"
                and child.child_task_id
                and sealed_messages
                and link.physical_run_id
                and sealed_messages.get((link.physical_run_id, message.id)) == message.content
            )
        ):
            content = await inspect_text(
                policy,
                redact_protocol_data("messages", message.content, redact_memory=False),
                direction="egress",
            )
        if not content and not safe_calls:
            continue
        await identifiers(message.id, runtime=True)
        result.messages[message.id] = AssistantMessage(
            id=message.id, subagent_run_id=owner, content=content, tool_calls=safe_calls
        )
        result.links[message.id] = _link(
            message.id, link, child.parent_message_id, child.parent_tool_call_id
        )

    await _add_result_and_usage(
        snapshot,
        result,
        links,
        issuers,
        children,
        policy,
        sealed_messages,
        approved_resumes,
        identifiers,
    )
    return result


async def _add_result_and_usage(
    snapshot: AgUiSnapshot,
    result: SnapshotChildren,
    links: dict[str, AgUiSnapshotMessageLink],
    issuers: _Issuers,
    children: dict[str, SnapshotSubagent],
    policy: GatePolicy,
    sealed_messages: Mapping[tuple[str, str], str] | None,
    approved_resumes: Mapping[str, ApprovalIssuance] | None,
    identifiers: CheckIdentifiers,
) -> None:
    for message in snapshot.messages:
        if not isinstance(message, (ToolMessage, ActivityMessage)):
            continue
        link = links.get(message.id)
        if (
            not link
            or not link.physical_run_id
            or not link.run_id
            or link.subagent_run_id != message.subagent_run_id
        ):
            continue
        owner = message.subagent_run_id
        if owner and (
            owner not in children
            or children[owner].run_id != link.run_id
            or children[owner].physical_run_id != link.physical_run_id
        ):
            continue
        if isinstance(message, ToolMessage):
            call = message.tool_call_id
            parent_call = link.parent_tool_call_id
            issuer = issuers.get((link.physical_run_id, link.run_id, owner, call))
            outcome = None
            if policy.surface == "web_chat" and owner is None:
                outcome = saved_write_failure(
                    {"content": message.content, "metadata": message.metadata}
                )
            if (
                outcome
                and issuer is None
                and approved_resumes
                and (proof := approved_resumes.get(call))
                and proof.resumed_run == (link.physical_run_id, link.run_id)
                and proof.tool_name != DELEGATION_TOOL
            ):
                issuer = issuers.get((proof.decision.physical_run_id, proof.run_id, None, call))
                if issuer and parent_call is None:
                    parent_call = call
                await identifiers(link.physical_run_id, runtime=True, server=True)
                if link.run_id != link.physical_run_id:
                    await identifiers(link.run_id)
            if not (
                issuer
                and message.id == public_tool_result_id(call)
                and link.parent_message_id == issuer[0]
                and parent_call == call
                and issuer[0] in (result.messages if owner else result.root_calls)
            ):
                continue
            content = ""
            if (
                policy.surface == "web_chat"
                and issuer[1] == DELEGATION_TOOL
                and sealed_messages
                and (link.physical_run_id, message.id) in sealed_messages
                and any(
                    child.parent_tool_call_id == call
                    and child.child_task_id
                    and child.physical_run_id == link.physical_run_id
                    for child in children.values()
                )
            ):
                content = await inspect_text(
                    policy,
                    redact_protocol_data(
                        "messages",
                        sealed_messages[link.physical_run_id, message.id],
                        redact_memory=False,
                    ),
                    direction="egress",
                )
            metadata = None
            if outcome and issuer[1] != DELEGATION_TOOL:
                content = write_notice(outcome)
                metadata = write_metadata(outcome)
            result.messages[message.id] = ToolMessage(
                id=message.id,
                subagent_run_id=owner,
                tool_call_id=call,
                content=content,
                metadata=metadata,
            )
            result.links[message.id] = _link(message.id, link, issuer[0], call)
        elif owner and message.activity_type == "moldy.usage":
            parent_id = link.parent_message_id
            if not parent_id or not isinstance(
                parent_message := result.messages.get(parent_id), AssistantMessage
            ):
                continue
            if (
                parent_message.subagent_run_id != owner
                or message.content.get("run_id") != link.run_id
                or message.content.get("public_message_id") != parent_id
                or message.content.get("assistant_msg_id", parent_id) != parent_id
                or message.id != public_activity_message_id(link.run_id, owner, "usage", parent_id)
                or link.parent_tool_call_id not in (None, children[owner].parent_tool_call_id)
            ):
                continue
            usage = public_usage(message.content)
            if usage is None:
                continue
            usage.update(run_id=link.run_id, public_message_id=parent_id)
            result.messages[message.id] = ActivityMessage(
                id=message.id, activity_type="moldy.usage", subagent_run_id=owner, content=usage
            )
            result.links[message.id] = _link(
                message.id, link, parent_id, children[owner].parent_tool_call_id
            )


def _link(
    mid: str, source: AgUiSnapshotMessageLink, parent: str | None, call: str | None
) -> AgUiSnapshotMessageLink:
    return AgUiSnapshotMessageLink(
        message_id=mid,
        run_id=source.run_id,
        physical_run_id=source.physical_run_id,
        subagent_run_id=source.subagent_run_id,
        parent_message_id=parent,
        parent_tool_call_id=call,
    )
