"""Project authorized historical chat data under the recipient's current policy."""

from __future__ import annotations

import copy
import math
from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from ag_ui.core import ActivityMessage, AssistantMessage, UserMessage

from app.agent_runtime.ag_ui_v1_activities import public_activity_message_id
from app.agent_runtime.ag_ui_v1_activity_payloads import public_usage
from app.agent_runtime.ag_ui_v1_outcomes import PUBLIC_RUN_ERROR_CODES
from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
from app.conversation_gate.approval_ids import ApprovalIssuance, bound_approvals
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.history_ids import (
    checked_history_input_id,
    checked_saved_id,
    saved_history_scope,
    saved_input_uuid,
)
from app.conversation_gate.ingress import (
    inspect_text,
    inspect_with_observations,
    is_private_egress_identifier,
    server_random_uuid,
)
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.snapshot_children import project_snapshot_children
from app.conversation_gate.web_content import is_graph_interrupt_id
from app.models.conversation_run import RUN_STATUS_VALUES
from app.schemas.ag_ui_snapshot import AgUiSnapshot, AgUiSnapshotMessageLink, PublicMessage
from app.schemas.conversation import (
    MessageFeedbackBrief,
    MessageResponse,
    MessagesEnvelope,
    TokenUsageBreakdown,
)
from app.schemas.conversation_graph_input import (
    GOAL_AUTHOR,
    INBOX_AUTHOR,
    INBOX_STEER_AUTHOR,
    STEER_AUTHOR,
)
from app.schemas.conversation_run import ConversationRunMetricsResponse, ConversationRunResponse

_INPUT_STATUS = {"claimed", "pending", "failed", "canceled"}
_RUN_STATUS = {*RUN_STATUS_VALUES, *_INPUT_STATUS}
_LINK_IDS = {
    "message_id",
    "ui_message_id",
    "run_id",
    "physical_run_id",
    "parent_message_id",
}
_SNAPSHOT_IDS = {
    "thread_id",
    "run_id",
    "selected_physical_run_id",
    "latest_physical_run_id",
    "active_run_id",
    "physical_run_id",
    "input_id",
    "failed_physical_run_id",
}
_RUN_FIELDS = {
    "id",
    "agent_id",
    "conversation_id",
    "parent_run_id",
    "status",
    "source",
    "steer_enabled",
    "refusal_retried",
    "cancel_requested_at",
    "cancellation_acknowledged_at",
    "started_at",
    "completed_at",
    "heartbeat_at",
    "created_at",
    "updated_at",
}
_METRIC_FIELDS = {
    "elapsed_ms",
    "ttft_ms",
    "generation_ms",
    "tokens_per_second",
    "prompt_tokens",
    "completion_tokens",
    "cache_creation_tokens",
    "cache_read_tokens",
    "estimated_cost",
    "usage_complete",
    "root_tool_calls",
    "descendant_tool_calls",
    "root_subagent_calls",
    "descendant_subagent_calls",
    "activity_truncated",
}


def verified_display_run_ids(display: MessagesEnvelope | None) -> set[str]:
    """Only for run metadata loaded from the owner's scoped conversation query.

    The latest physical run can belong to a sibling when an older branch is selected.
    """
    if display is None:
        return set()
    return {
        str(value)
        for run in (display.active_run, display.latest_run)
        if run is not None
        for value in (run.id, run.agent_id, run.parent_run_id)
        if value is not None
    }


def protect_run_metadata[T: ConversationRunResponse](run: T | None) -> T | None:
    """Return only structured fields from a regular chat run the caller already authorized."""
    if (
        run is None
        or run.status not in RUN_STATUS_VALUES
        or run.source not in ("chat", "start", "edit", "regenerate", "resume")
    ):
        return None
    metrics = None
    if run.metrics:
        values = run.metrics.model_dump(include=_METRIC_FIELDS)
        for key, value in values.items():
            if isinstance(value, float) and not math.isfinite(value):
                values[key] = None
        metrics = ConversationRunMetricsResponse.model_validate(
            {
                **values,
                "activity_json": [],
                "terminal_state": run.metrics.terminal_state
                if run.metrics.terminal_state in RUN_STATUS_VALUES
                else None,
            }
        )
    return type(run).model_validate(
        {
            **run.model_dump(include=_RUN_FIELDS),
            "metrics": metrics,
            "error_code": run.error_code if run.error_code in PUBLIC_RUN_ERROR_CODES else None,
        }
    )


def _derived_ui_id(value: UUID, runtime_id: str | None) -> bool:
    if not runtime_id or len(runtime_id) > 512:
        return False
    try:
        return value == uuid5(NAMESPACE_URL, runtime_id)
    except UnicodeEncodeError:
        return False


@contextmanager
def _read_secrets(values: Collection[str] | None) -> Iterator[None]:
    token = set_run_secrets(values) if values is not None else None
    try:
        yield
    finally:
        if token is not None:
            reset_run_secrets(token)


def _canonical_uuid(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


_IdentifierKind = Literal[True, "runtime", "unverified", "server", "scoped", "saved"]
"""``unverified`` is a chat or run ID that the caller did not prove to be the reader's own.

``saved`` is a random question or run ID that passed the check of new input or predates it.
"""


class _HistoryProjection:
    def __init__(
        self,
        policy: GatePolicy,
        verified_server_ids: Collection[str],
        verified_input_ids: Collection[str] = (),
        verified_checkpoint_ids: Collection[str] = (),
    ) -> None:
        self.policy = policy
        self.verified_input_ids = frozenset(verified_input_ids)
        self.verified_checkpoint_ids = frozenset(verified_checkpoint_ids)
        self.verified_server_ids = frozenset(verified_server_ids)
        self.approvals: dict[str, ApprovalIssuance] = {}
        self.withheld_checkpoints: set[str] = set()
        self.checked: set[tuple[str, _IdentifierKind]] = set()

    async def _identifier(self, value: str | None, kind: _IdentifierKind) -> None:
        if value is None or (value, kind) in self.checked:
            return
        if not 1 <= len(value) <= 512:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if kind == "saved":
            with saved_history_scope():
                await checked_history_input_id(self.policy, value, direction="egress")
        elif kind == "runtime":
            await checked_saved_id(self.policy, value, direction="egress")
        else:
            await inspect_text(
                self.policy,
                value,
                identifier="runtime" if kind == "unverified" else kind,
                direction="egress",
            )
        self.checked.add((value, kind))

    async def identifiers(
        self, *values: str | None, runtime: bool = False, server: bool = False
    ) -> None:
        for value in values:
            if server and value in self.verified_server_ids:
                await self._identifier(value, "scoped")
            elif server and runtime:
                await self._identifier(value, "unverified")
            elif value is not None and not runtime and saved_input_uuid(self.policy, value):
                await self._identifier(value, "saved")
            else:
                await self._identifier(value, "runtime" if runtime else True)

    async def root_message_id(self, mid: str) -> None:
        proof = self.approvals.get(mid)
        if proof and proof.decision.message_id == mid:
            return
        await self.identifiers(mid, runtime=True)

    async def user_identifier(self, value: str | None) -> None:
        if value is not None and saved_input_uuid(self.policy, value):
            await self._identifier(value, "saved")
            return
        await self._identifier(value, "server" if value in self.verified_input_ids else True)

    async def checkpoint(self, value: str | None) -> str | None:
        if value is None or value in self.withheld_checkpoints:
            return None
        try:
            await self._identifier(
                value, "server" if value in self.verified_checkpoint_ids else "runtime"
            )
        except GateRejected as failure:
            if (
                failure.reason != GateReason.POLICY_BLOCKED
                or value not in self.verified_checkpoint_ids
                or is_private_egress_identifier(value)
            ):
                raise
            self.withheld_checkpoints.add(value)
            return None
        return value

    async def sibling_checkpoints(self, values: list[str]) -> list[str]:
        checked = [await self.checkpoint(value) for value in values]
        return [] if None in checked else values

    async def ui_identifier(self, value: UUID, *, derived: set[UUID], runtime: bool) -> None:
        if value in derived:
            await self._identifier(str(value), "scoped")
        else:
            await self.identifiers(str(value), runtime=runtime)

    async def text(self, body: str) -> str:
        value = redact_protocol_data("messages", body, redact_memory=False)
        return await inspect_text(self.policy, value, direction="egress")

    async def requirements(self, items: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
        """Connection requirements: ids inspected like every other id, free text (names,
        scope) like a body."""
        if items is None:
            return None
        out: list[dict[str, Any]] = []
        for item in items:
            safe = copy.deepcopy(item)
            resource = dict(safe.get("resource") or {})
            if isinstance(resource.get("name"), str):
                resource["name"] = await self.text(resource["name"])
            connect = dict(safe.get("connect") or {})
            for holder, key in ((resource, "id"), (connect, "credential_id")):
                value = holder.get(key)
                if value is None:
                    continue
                if _canonical_uuid(value):
                    await self._identifier(value, "server")
                else:
                    holder[key] = None
            for key in ("definition_key", "scope"):
                if isinstance(connect.get(key), str):
                    connect[key] = await self.text(connect[key])
            safe["resource"], safe["connect"] = resource, connect
            safe["tool_names"] = [
                await self.text(name)
                for name in safe.get("tool_names") or []
                if isinstance(name, str)
            ]
            out.append(safe)
        return out

    async def display(
        self,
        envelope: MessagesEnvelope,
        *,
        linked_rows: set[str] | None = None,
        owner: bool = False,
    ) -> MessagesEnvelope:
        private_web = self.policy.surface == "web_chat" and (owner or linked_rows is not None)
        rows: list[MessageResponse] = []
        derived = {
            row.id
            for row in envelope.messages
            if _derived_ui_id(row.id, row.runtime_message_id)
            or row.runtime_message_id == str(row.id)
            and (
                row.role == "tool"
                and server_random_uuid(str(row.id))
                or row.role == "user"
                and (
                    row.runtime_message_id in self.verified_input_ids
                    or saved_input_uuid(self.policy, str(row.id))
                )
            )
        }
        last_user = len(envelope.messages)
        if linked_rows is None and (
            envelope.unfinished_turn
            or envelope.active_run is not None
            or envelope.latest_run is not None
            and envelope.latest_run.status != "completed"
        ):
            last_user = max(
                (i for i, row in enumerate(envelope.messages) if row.role == "user"), default=-1
            )
        for index, row in enumerate(envelope.messages):
            tool = private_web and row.role == "tool" and bool(row.tool_call_id)
            if (not tool and row.role not in ("user", "assistant")) or (
                row.role == "assistant" and index > last_user
            ):
                continue
            if linked_rows is not None and str(row.id) not in linked_rows:
                continue
            checkpoint = await self.checkpoint(row.branch_checkpoint_id)
            siblings = await self.sibling_checkpoints(row.sibling_checkpoint_ids)
            keep_branch_positions = len(siblings) == len(row.sibling_checkpoint_ids)
            if row.role == "user":
                await self.user_identifier(row.runtime_message_id)
            elif tool and row.runtime_message_id:
                await checked_saved_id(
                    self.policy, row.runtime_message_id, direction="egress", tool=True
                )
            else:
                await self.identifiers(row.runtime_message_id, runtime=True)
            await self.identifiers(str(row.conversation_id), runtime=True, server=True)
            await self.ui_identifier(row.id, derived=derived, runtime=row.role == "assistant")
            if row.parent_id:
                await self.ui_identifier(row.parent_id, derived=derived, runtime=True)
            for sibling in row.siblings:
                await self.ui_identifier(sibling, derived=derived, runtime=True)
            content = ""
            if linked_rows is None:
                content = await self.text(row.content)
            if tool:
                await checked_saved_id(
                    self.policy, row.tool_call_id or "", direction="egress", tool=True
                )
            attachments = []
            if private_web and row.role == "user":
                for item in row.attachments or []:
                    await self._identifier(str(item.id), "scoped")
                    await self._identifier(item.mime_type, True)
                    attachments.append(
                        item.model_copy(
                            update={
                                "filename": await self.text(item.filename),
                                "url": f"/api/uploads/{item.id}",
                            }
                        )
                    )
            usage = public_usage(row.usage.model_dump()) if row.usage else None
            rows.append(
                MessageResponse(
                    id=row.id,
                    conversation_id=row.conversation_id,
                    role=row.role,
                    content=content,
                    attachments=attachments or None,
                    tool_call_id=row.tool_call_id if tool else None,
                    runtime_message_id=row.runtime_message_id,
                    created_at=row.created_at,
                    parent_id=row.parent_id,
                    siblings=row.siblings if keep_branch_positions else [],
                    branch_index=row.branch_index if keep_branch_positions else None,
                    branch_total=row.branch_total if keep_branch_positions else None,
                    branch_checkpoint_id=checkpoint,
                    sibling_checkpoint_ids=siblings,
                    is_steer=row.is_steer,
                    is_inbox_input=row.is_inbox_input,
                    feedback=MessageFeedbackBrief(rating=row.feedback.rating)
                    if row.feedback and row.feedback.rating in ("up", "down")
                    else None,
                    usage=TokenUsageBreakdown.model_validate(usage)
                    if usage and {"cache_creation_tokens", "cache_read_tokens"} <= usage.keys()
                    else None,
                )
            )
        active_checkpoint = await self.checkpoint(envelope.active_checkpoint_id)
        if envelope.active_tip_message_id:
            await self.ui_identifier(envelope.active_tip_message_id, derived=derived, runtime=True)
        for run in (envelope.latest_run, envelope.active_run):
            if run:
                await self.identifiers(
                    *(
                        str(ref)
                        for ref in (run.id, run.agent_id, run.conversation_id, run.parent_run_id)
                        if ref
                    ),
                    runtime=True,
                    server=True,
                )
        return MessagesEnvelope(
            export_title=await self.text(envelope.export_title)
            if linked_rows is None and envelope.export_title is not None
            else None,
            messages=rows,
            active_run=protect_run_metadata(envelope.active_run),
            latest_run=protect_run_metadata(envelope.latest_run),
            conversation_source=envelope.conversation_source
            if envelope.conversation_source in ("ui", "draft")
            else None,
            active_tip_message_id=envelope.active_tip_message_id,
            active_checkpoint_id=active_checkpoint,
            total_estimated_cost=envelope.total_estimated_cost
            if math.isfinite(envelope.total_estimated_cost)
            else 0,
        )

    async def snapshot(
        self,
        snapshot: AgUiSnapshot,
        unfinished_run_ids: Collection[str],
        authorized_children: Collection[tuple[str, str]],
        base_checkpoint: str | None,
        sealed_messages: Mapping[tuple[str, str], str] | None = None,
    ) -> AgUiSnapshot:
        ids = snapshot.model_dump(include=_SNAPSHOT_IDS)
        for public, physical in (
            (snapshot.run_id, snapshot.selected_physical_run_id),
            (snapshot.active_run_id, snapshot.physical_run_id),
        ):
            if public != physical:
                await self.identifiers(public)
        if base_checkpoint and await self.checkpoint(base_checkpoint) is None:
            from app.services.ag_ui_read_target import snapshot_required

            raise snapshot_required()
        await self.identifiers(
            *(value for key, value in ids.items() if key not in {"run_id", "active_run_id"}),
            runtime=True,
            server=True,
        )
        ids["checkpoint_id"] = await self.checkpoint(snapshot.checkpoint_id)
        unfinished = set(unfinished_run_ids)
        unfinished.update(
            ref for ref in (snapshot.physical_run_id, snapshot.failed_physical_run_id) if ref
        )
        if snapshot.run_status not in (None, "completed") and snapshot.selected_physical_run_id:
            unfinished.add(snapshot.selected_physical_run_id)
        complete_links = {
            link.message_id
            for link in snapshot.message_links
            if link.physical_run_id and link.physical_run_id not in unfinished
        }
        children = await project_snapshot_children(
            snapshot,
            self.policy,
            identifiers=self.identifiers,
            root_message_id=self.root_message_id,
            approved_resumes={
                call: proof
                for call, proof in self.approvals.items()
                if proof.decision.decision in ("approve", "edit")
                and proof.resumed_run
                and proof.resumed_run[0] in self.verified_server_ids
                and proof.resumed_run[0] not in unfinished
            },
            unfinished_run_ids=unfinished,
            authorized_children=authorized_children,
            sealed_messages=sealed_messages,
        )
        source_links = {link.message_id: link for link in snapshot.message_links}
        child_ids = {
            link.message_id
            for link in snapshot.message_links
            if link.subagent_run_id or link.parent_tool_call_id
        }
        messages: list[PublicMessage] = []
        if self.policy.surface == "web_chat" and sealed_messages:
            for item in snapshot.messages:
                link = source_links.get(item.id)
                if (
                    isinstance(item, AssistantMessage)
                    and link
                    and link.physical_run_id
                    and sealed_messages.get((link.physical_run_id, item.id)) == item.content
                ):
                    complete_links.add(item.id)
        assistant_ids = {
            message.id
            for message in snapshot.messages
            if isinstance(message, AssistantMessage)
            and not message.subagent_run_id
            and message.id not in child_ids
            and message.content
            and (not unfinished or message.id in complete_links)
        }
        for message in snapshot.messages:
            if scoped := children.messages.get(message.id):
                messages.append(scoped)
                continue
            if message.subagent_run_id is not None or message.id in child_ids:
                continue
            if isinstance(message, UserMessage):
                body = (
                    message.content
                    if isinstance(message.content, str)
                    else "".join(part.text for part in message.content if part.type == "text")
                )
                content = await self.text(body)
                name = (
                    message.name
                    if message.name in (GOAL_AUTHOR, INBOX_AUTHOR, STEER_AUTHOR, INBOX_STEER_AUTHOR)
                    else None
                )
                messages.append(UserMessage(id=message.id, content=content, name=name))
            elif isinstance(message, AssistantMessage):
                calls = children.root_calls.get(message.id)
                if message.id not in assistant_ids and not calls:
                    continue
                content = None
                if message.id in assistant_ids:
                    content = await self.text(message.content or "")
                messages.append(AssistantMessage(id=message.id, content=content, tool_calls=calls))
            elif isinstance(message, ActivityMessage) and message.activity_type == "moldy.ui_data":
                from app.conversation_gate.main_visuals import checked_visual

                link = source_links.get(message.id)
                if (
                    not link
                    or not link.run_id
                    or not link.parent_message_id
                    or link.parent_message_id not in assistant_ids
                ):
                    continue
                parent = link.parent_message_id
                owner = source_links.get(parent)
                if not owner or owner.run_id != link.run_id:
                    continue
                card = await checked_visual(
                    self.policy, message.id, message.content, run_id=link.run_id, parent=parent
                )
                if card:
                    messages.append(
                        ActivityMessage(id=message.id, activity_type="moldy.ui_data", content=card)
                    )
            elif isinstance(message, ActivityMessage) and message.activity_type == "moldy.usage":
                link = source_links.get(message.id)
                if not link or not link.run_id or link.parent_message_id not in assistant_ids:
                    continue
                parent = link.parent_message_id
                owner = source_links.get(parent)
                if not owner or (owner.run_id, owner.physical_run_id) != (
                    link.run_id,
                    link.physical_run_id,
                ):
                    continue
                if message.id != public_activity_message_id(link.run_id, None, "usage", parent):
                    continue
                usage = public_usage(message.content)
                if usage is None or message.content.get("run_id") != link.run_id:
                    continue
                if any(
                    message.content[key] != parent
                    for key in ("public_message_id", "assistant_msg_id")
                    if key in message.content
                ):
                    continue
                usage.update(run_id=link.run_id, public_message_id=parent)
                messages.append(
                    ActivityMessage(id=message.id, activity_type="moldy.usage", content=usage)
                )
            else:
                continue
            if message.role == "user":
                await self.user_identifier(message.id)
            elif message.role != "activity":
                await self.root_message_id(message.id)

        kept = {message.id for message in messages}
        verified_user_rows = {
            message.id
            for message in messages
            if message.role == "user" and message.id in self.verified_input_ids
        }
        parents = {link.message_id: link.parent_message_id for link in snapshot.message_links}
        resolved: dict[str, str | None] = {
            message.id: message.id
            for message in messages
            if message.role in ("user", "assistant") and message.subagent_run_id is None
        }

        def retained_ancestor(mid: str | None) -> str | None:
            visited: set[str] = set()
            while mid is not None and mid not in resolved and mid not in visited:
                visited.add(mid)
                mid = parents.get(mid)
            result = resolved.get(mid) if mid is not None else None
            for hidden in visited:
                resolved[hidden] = result
            return result

        links: list[AgUiSnapshotMessageLink] = []
        for link in snapshot.message_links:
            if scoped_link := children.links.get(link.message_id):
                links.append(scoped_link)
                continue
            if link.message_id not in kept or link.subagent_run_id or link.parent_tool_call_id:
                continue
            refs = link.model_dump(include=_LINK_IDS)
            parent = retained_ancestor(link.parent_message_id)
            refs["parent_message_id"] = parent if parent != link.message_id else None
            if link.run_id != link.physical_run_id:
                await self.identifiers(link.run_id)
            if link.ui_message_id == link.message_id and link.message_id in verified_user_rows:
                await self.user_identifier(link.message_id)
            elif link.ui_message_id:
                try:
                    ui_id = UUID(link.ui_message_id)
                except ValueError:
                    ui_id = None
                if (
                    ui_id is not None
                    and str(ui_id) == link.ui_message_id
                    and _derived_ui_id(ui_id, link.message_id)
                ):
                    await self.ui_identifier(ui_id, derived={ui_id}, runtime=True)
                else:
                    await self.identifiers(link.ui_message_id, runtime=True)
            await self.identifiers(link.physical_run_id, runtime=True, server=True)
            links.append(
                AgUiSnapshotMessageLink.model_validate(
                    {
                        **refs,
                        "unconfirmed_effect": link.unconfirmed_effect
                        if self.policy.surface == "web_chat"
                        and (
                            link.message_id in assistant_ids
                            or link.message_id in children.root_calls
                        )
                        else None,
                        "quota_stop": link.quota_stop
                        if self.policy.surface == "web_chat" and link.message_id in assistant_ids
                        else None,
                        "connection_skipped": await self.requirements(link.connection_skipped),
                        "created_at": link.created_at,
                        "checkpoint_id": await self.checkpoint(link.checkpoint_id),
                        "parent_checkpoint_id": await self.checkpoint(link.parent_checkpoint_id),
                        "sibling_checkpoint_ids": await self.sibling_checkpoints(
                            link.sibling_checkpoint_ids
                        ),
                    }
                )
            )
        linked_rows = {link.ui_message_id for link in links if link.ui_message_id}
        if self.policy.surface == "web_chat" and snapshot.todos:
            todos = []
            for todo in snapshot.todos:
                await self.identifiers(todo.id, runtime=True)
                todos.append(todo.model_copy(update={"content": await self.text(todo.content)}))
            ids["todos"] = todos
        if self.policy.surface == "web_chat" and snapshot.approval_decisions:
            decisions = []
            for decision in snapshot.approval_decisions:
                if decision.subagent_run_id is None:
                    proof = self.approvals.get(decision.tool_call_id)
                    if proof:
                        if decision.message_id != decision.tool_call_id:
                            await self.identifiers(decision.message_id, runtime=True)
                    else:
                        await self.identifiers(
                            decision.message_id, decision.tool_call_id, runtime=True
                        )
                    if not is_graph_interrupt_id(decision.interrupt_id):
                        await self.identifiers(decision.interrupt_id, runtime=True)
                    await self._identifier(decision.physical_run_id, "scoped")
                    if (
                        not proof
                        or proof.tool_name != "execute_in_skill"
                        or decision.decision != "approve"
                    ):
                        decision = decision.model_copy(update={"skill_outcome": None})
                    decisions.append(decision)
            ids["approval_decisions"] = decisions
        if self.policy.surface == "web_chat" and snapshot.interrupts:
            from app.conversation_gate.web_content import checked_interrupt

            await self.identifiers(snapshot.interrupt_run_id)
            await self.identifiers(snapshot.physical_interrupt_run_id, runtime=True, server=True)
            ids.update(
                interrupt_run_id=snapshot.interrupt_run_id,
                physical_interrupt_run_id=snapshot.physical_interrupt_run_id,
                interrupts=[
                    await checked_interrupt(self.policy, item) for item in snapshot.interrupts
                ],
            )
        return AgUiSnapshot.model_validate(
            {
                **ids,
                "messages": messages,
                "message_links": links,
                "subagents": children.subagents,
                "display": await self.display(snapshot.display, linked_rows=linked_rows)
                if snapshot.display
                else None,
                "active_tip_message_id": retained_ancestor(snapshot.active_tip_message_id),
                "run_status": snapshot.run_status if snapshot.run_status in _RUN_STATUS else None,
                "input_status": snapshot.input_status
                if snapshot.input_status in _INPUT_STATUS
                else None,
                "input_revision": snapshot.input_revision,
                "position": snapshot.position,
                "queue_status": snapshot.queue_status
                if snapshot.queue_status in _INPUT_STATUS
                else None,
                "error_code": snapshot.error_code
                if snapshot.error_code in PUBLIC_RUN_ERROR_CODES
                else None,
                "cursor": None
                if any(
                    isinstance(m, AssistantMessage)
                    and m.content
                    and not m.subagent_run_id
                    and m.id not in assistant_ids
                    for m in snapshot.messages
                )
                else snapshot.cursor,
            }
        )


async def protect_snapshot(
    snapshot: AgUiSnapshot,
    policy: GatePolicy,
    *,
    unfinished_run_ids: Collection[str] = (),
    authorized_children: Collection[tuple[str, str]] = (),
    verified_server_ids: Collection[str] = (),
    approval_issuances: Mapping[str, ApprovalIssuance] | None = None,
    verified_input_ids: Collection[str] = (),
    verified_checkpoint_ids: Collection[str] = (),
    base_checkpoint: str | None = None,
    sealed_messages: Mapping[tuple[str, str], str] | None = None,
    secret_values: Collection[str] | None = None,
) -> AgUiSnapshot:
    if policy.mode == "off":
        return snapshot
    with _read_secrets(secret_values):
        await inspect_text(policy, "", direction="egress")
        projection = _HistoryProjection(
            policy, verified_server_ids, verified_input_ids, verified_checkpoint_ids
        )
        if approval_issuances and policy.surface == "web_chat":
            projection.approvals = bound_approvals(
                snapshot, policy.tenant_id, projection.verified_server_ids, approval_issuances
            )
            for call_id, proof in projection.approvals.items():
                await inspect_with_observations(
                    policy, call_id, identifier=proof, direction="egress"
                )
        return await projection.snapshot(
            snapshot, unfinished_run_ids, authorized_children, base_checkpoint, sealed_messages
        )


async def protect_transcript(
    envelope: MessagesEnvelope,
    policy: GatePolicy,
    *,
    verified_server_ids: Collection[str] = (),
    verified_input_ids: Collection[str] = (),
    verified_checkpoint_ids: Collection[str] = (),
    secret_values: Collection[str] | None = None,
    owner: bool = False,
) -> MessagesEnvelope:
    if policy.mode == "off":
        return envelope
    with _read_secrets(secret_values):
        await inspect_text(policy, "", direction="egress")
        projection = _HistoryProjection(
            policy, verified_server_ids, verified_input_ids, verified_checkpoint_ids
        )
        return await projection.display(envelope, owner=owner)
