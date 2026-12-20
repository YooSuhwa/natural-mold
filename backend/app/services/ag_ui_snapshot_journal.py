"""Recover one authorized run from the same committed frames used for reattachment."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.ag_ui_v1 import public_subagent_id
from app.agent_runtime.ag_ui_v1_activities import PUBLIC_ACTIVITY_TYPES
from app.agent_runtime.ag_ui_v1_children import (
    Namespace,
    journal_namespace,
    public_journal_namespace,
)
from app.agent_runtime.ag_ui_v1_issuance import ToolContinuation, public_tool_result_id
from app.agent_runtime.ag_ui_visibility import ChildVisibility
from app.agent_runtime.protocol_events import protocol_interrupts_from_event
from app.approvals.service import approval_actions
from app.authz.org_context import OrgContext
from app.error_codes import resume_not_found
from app.exceptions import ConflictError
from app.models.conversation import Conversation
from app.models.conversation_run import RUN_TERMINAL_STATUSES, ConversationRun
from app.schemas.ag_ui_snapshot import SkillOutcome
from app.services.ag_ui_child_terminal_statuses import live_child_snapshot_statuses
from app.services.ag_ui_journal import JournalPage, read_journal_page
from app.services.ag_ui_read_cursor import CursorScope
from app.services.ag_ui_read_pending import CurrentReadInterrupts, current_read_interrupts
from app.services.ag_ui_read_projection import CommittedProjection
from app.services.ag_ui_read_target import ReadTarget, resolve_read_target, snapshot_required
from app.services.ag_ui_snapshot_projection import AgUiRunSnapshot, Row
from app.services.ag_ui_tool_continuation_cache import (
    ContinuationCache,
    IssuanceScope,
    committed_source_digest,
    redaction_digest,
)


@dataclass(slots=True)
class SnapshotRunReplay:
    visibility: ChildVisibility
    scope: CursorScope | None = None
    messages: list[Row] = field(default_factory=list)
    message_links: dict[str, Row] = field(default_factory=dict)
    root_issuances: dict[tuple[str | None, str], str] = field(default_factory=dict)
    subagents: list[Row] = field(default_factory=list)
    todos_by_owner: dict[str | None, list[Row]] = field(default_factory=dict)
    legacy_users: list[Row] = field(default_factory=list)
    child_namespaces: dict[Namespace, str] = field(default_factory=dict)
    pending_namespaces: dict[str, Namespace] = field(default_factory=dict)
    approval_interrupt_owners: dict[str, str | None] = field(default_factory=dict)
    sealed_messages: dict[str, str] = field(default_factory=dict, repr=False)
    approval_arguments: dict[str, str] = field(default_factory=dict, repr=False)
    unresolved_pending_namespaces: dict[str, Namespace | None] = field(default_factory=dict)
    cursor: str | None = None
    complete: bool = False
    tool_continuations: tuple[ToolContinuation, ...] = ()
    input_id: UUID | None = None
    skill_results: dict[str, SkillOutcome | None] = field(default_factory=dict)

    def observe_skill_result(self, frame: Mapping[str, object]) -> None:
        """Save only the outcome of an authorized resumed call, never its result body."""
        if (
            frame.get("type") != "TOOL_CALL_RESULT"
            or frame.get("subagentRunId") is not None
            or not isinstance(call := frame.get("toolCallId"), str)
            or not any(
                c.owner is None and c.name == "execute_in_skill" and c.public_id == call
                for c in self.tool_continuations
            )
        ):
            return
        if (
            call in self.skill_results
            or frame.get("messageId") != public_tool_result_id(call)
            or not isinstance(frame.get("content"), str)
        ):
            self.skill_results[call] = None
            return
        metadata = frame.get("metadata")
        detail = metadata.get("moldy") if isinstance(metadata, Mapping) else None
        failed = detail.get("isError", False) if isinstance(detail, Mapping) else False
        self.skill_results[call] = (
            ("failed" if failed else "completed") if type(failed) is bool else None
        )

    @classmethod
    def from_target(cls, target: ReadTarget) -> SnapshotRunReplay:
        return cls(
            visibility=target.visibility,
            input_id=target.input_id,
            scope=target.scope,
            tool_continuations=target.tool_continuations,
        )


@dataclass
class _ObservedOwners:
    """Match observed namespaces to public children emitted by the authorized projector."""

    namespaces: set[Namespace] = field(default_factory=set)
    pending: dict[str, set[Namespace]] = field(default_factory=dict)
    tool_approval_ids: set[str] = field(default_factory=set)
    other_interrupt_ids: set[str] = field(default_factory=set)

    def observe(self, page: JournalPage) -> None:
        for entry in page.entries:
            for event in entry.events:
                namespace = public_journal_namespace(event)
                if namespace is None:
                    continue
                if namespace:
                    self.namespaces.add(namespace)
                for interrupt in protocol_interrupts_from_event(event):
                    owner_ns = journal_namespace(interrupt["ns"])
                    if owner_ns is None:
                        continue
                    owner_ns = owner_ns or namespace
                    ident, payload = interrupt["id"], interrupt["value"]
                    self.pending.setdefault(ident, set()).add(owner_ns)
                    if (
                        isinstance(payload, Mapping)
                        and payload.get("type") in (None, "approval")
                        and isinstance(payload.get("review_configs"), list)
                        and approval_actions(payload) is not None
                    ):
                        self.tool_approval_ids.add(ident)
                    elif isinstance(payload, Mapping) and (
                        isinstance(payload.get("type"), str) or "action_requests" in payload
                    ):
                        self.other_interrupt_ids.add(ident)
                    if owner_ns:
                        self.namespaces.add(owner_ns)

    def bind(self, result: SnapshotRunReplay, thread_id: str, handles: Mapping[str, str]) -> None:
        children = {row["subagentRunId"]: row for row in result.subagents}
        for ns in self.namespaces:
            public_id = public_subagent_id(thread_id, ns)
            child = children.get(public_id)
            if child is None:
                continue
            result.child_namespaces[ns] = public_id
            if (
                public_id in handles
                and child.get("parentToolCallId")
                and child.get("parentMessageId")
            ):
                child["childTaskId"] = handles[public_id]

        for interrupt_id, observed in self.pending.items():
            delegates = observed - {()}
            tool_approval = (
                interrupt_id in self.tool_approval_ids
                and interrupt_id not in self.other_interrupt_ids
            )
            if tool_approval and observed == {()}:
                result.approval_interrupt_owners[interrupt_id] = None
            elif tool_approval and len(delegates) == 1:
                child = result.child_namespaces.get(next(iter(delegates)))
                if child:
                    result.approval_interrupt_owners[interrupt_id] = child
            if len(observed) == 1 and (ns := next(iter(observed))) in result.child_namespaces:
                result.pending_namespaces[interrupt_id] = ns
            elif any(observed):
                children_seen = observed - {()}
                result.unresolved_pending_namespaces[interrupt_id] = (
                    next(iter(children_seen)) if len(children_seen) == 1 else None
                )


async def replay_snapshot_run(
    db: AsyncSession,
    *,
    conversation: Conversation,
    context: OrgContext,
    run: ConversationRun,
    public_id: str,
    parent_public_id: str | None,
    secret_values: Collection[str],
    completed_root: ReadTarget | None = None,
    initial_page: JournalPage | None = None,
    continuation_cache: ContinuationCache | None = None,
) -> SnapshotRunReplay:
    """Materialize a finite committed prefix for a single authorized physical/public pair."""
    target = completed_root or await resolve_read_target(
        db, conversation, context, public_id, continuation_cache=continuation_cache
    )
    if (
        target.run is None
        or target.run.id != run.id
        or (parent_public_id is not None and parent_public_id != target.parent_public_id)
    ):
        raise resume_not_found()
    digest = (
        await committed_source_digest(db, conversation.id, run.id)
        if continuation_cache is not None
        and initial_page is None
        and run.status == "interrupted"
        and not target.delegated
        else None
    )
    task_results: dict[str, str] = {}
    completed_text: set[str] = set()
    projection = CommittedProjection(target, secret_values, task_results=task_results)
    fold = AgUiRunSnapshot(public_activity_types=PUBLIC_ACTIVITY_TYPES, physical_run_id=str(run.id))
    owners = _ObservedOwners()
    result = SnapshotRunReplay.from_target(target)
    horizon: int | None = None
    while True:
        page = initial_page or await read_journal_page(
            db,
            conversation=conversation,
            physical_run_id=run.id,
            after=projection.source_ordinal,
            snapshot=True,
            secret_values=secret_values,
        )
        initial_page = None
        if horizon is None:
            horizon = page.high_water
        if page.gap or page.high_water < horizon:
            return SnapshotRunReplay.from_target(target)
        if page.high_water > horizon:
            page = replace(
                page, entries=tuple(e for e in page.entries if e.ordinal <= horizon), has_more=True
            )
        current = (
            completed_root
            if completed_root is not None
            and projection.source_ordinal == 0
            and not page.has_more
            and page.trace_status == "completed"
            else await resolve_read_target(
                db, conversation, context, public_id, continuation_cache=continuation_cache
            )
        )
        if current.scope != target.scope or current.visibility != target.visibility:
            raise snapshot_required()
        last_ordinal = page.entries[-1].ordinal if page.entries else projection.source_ordinal
        last = last_ordinal == horizon
        if (not last and not page.has_more) or (page.has_more and not page.entries):
            return SnapshotRunReplay.from_target(target)
        pending = (
            await current_read_interrupts(db, conversation, context, current)
            if last
            and not page.has_more
            and current.run
            and current.run.status in RUN_TERMINAL_STATUSES
            else CurrentReadInterrupts()
        )
        try:
            batch = await projection.fold(current, page, pending)
        except ConflictError as exc:
            if exc.code != "AG_UI_SNAPSHOT_REQUIRED":
                raise
            return SnapshotRunReplay.from_target(current)
        for frame in batch.frames:
            if frame.event.get("type") == "TEXT_MESSAGE_END":
                completed_text.add(frame.event["messageId"])
            if result.tool_continuations:
                result.observe_skill_result(frame.event)
            fold.apply(frame.event, source_ordinal=frame.ordinal)
            result.cursor = frame.id
        for entry in page.entries:
            result.legacy_users.extend(entry.legacy_users)
        owners.observe(page)
        if last:
            break
    if (
        continuation_cache is not None
        and digest is not None
        and not page.has_more
        and not owners.namespaces
        and len(owners.tool_approval_ids) == 1
        and not owners.other_interrupt_ids
        and (calls := projection.interrupted_calls)
    ):
        scope = IssuanceScope(
            context.user_id,
            context.tenant_id,
            context.org_id,
            conversation.id,
            target.public_id,
            next(iter(owners.tool_approval_ids)),
            target.visibility,
            digest,
            redaction_digest(secret_values),
            target.tool_continuations,
        )
        continuation_cache.replayed[run.id] = (scope, calls)
    result.messages = fold.messages()
    result.approval_arguments = projection.approval_arguments()
    if target.output_policy and target.output_policy.surface == "web_chat":
        for row in result.messages:
            mid, content = row.get("id"), row.get("content")
            if not isinstance(mid, str):
                continue
            if mid in completed_text and isinstance(content, str):
                result.sealed_messages[mid] = content
            elif row["role"] == "tool" and mid in task_results:
                result.sealed_messages[mid] = task_results[mid]
    result.message_links = fold.links_by_id()
    result.root_issuances = projection.root_issuances
    result.subagents = fold.subagents()
    result.todos_by_owner = fold.todos_by_owner()
    result.complete = True
    owners.bind(result, str(conversation.id), projection.child_task_handles)
    if current.run and result.child_namespaces:
        live = await live_child_snapshot_statuses(
            db, conversation, context, current.run, current.visibility
        )
        if live:
            children = {row["subagentRunId"]: row for row in result.subagents}
            for ns, public_child in result.child_namespaces.items():
                child = children[public_child]
                task_id = child.get("childTaskId")
                if isinstance(task_id, str) and (status := live.get((ns, task_id))):
                    child["status"] = status
    return result
