"""Reconstruct an owned conversation from committed messages, journal frames and pending slots."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from uuid import UUID

from ag_ui.core import Interrupt, RunErrorEvent
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.ag_ui_v1_children import public_subagent_id
from app.agent_runtime.ag_ui_v1_issuance import ToolContinuation
from app.agent_runtime.ag_ui_v1_outcomes import PendingInterrupts, run_terminal_event
from app.agent_runtime.ag_ui_visibility import ChildVisibility
from app.agent_runtime.message_utils import parse_msg_id
from app.agent_runtime.projection_memo import projection_memo
from app.agent_runtime.protocol_egress import project_and_redact_protocol_data
from app.agent_runtime.protocol_events import ProtocolInterrupt
from app.agent_runtime.runtime.connection_guard import GUARD_PIN_KEY
from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.conversation_gate.approval_ids import ApprovalIssuance
from app.conversation_gate.snapshot import protect_snapshot, verified_display_run_ids
from app.credentials import connection_requirements as requirements
from app.error_codes import resume_not_found
from app.exceptions import NotFoundError
from app.models.conversation import Conversation
from app.models.conversation_run import RUN_ACTIVE_STATUSES, ConversationRun
from app.models.tool_connection_wait import ACTIVE as ACTIVE_WAITS
from app.models.tool_connection_wait import ToolConnectionWait
from app.schemas.ag_ui_snapshot import (
    AgUiSnapshot,
    AgUiSnapshotMessageLink,
    SkillOutcome,
    SnapshotQuotaStop,
    SnapshotTodo,
)
from app.schemas.conversation_graph_input import STEER_AUTHOR
from app.services.ag_ui_history_pages import HistoryWindow
from app.services.ag_ui_journal import read_completed_journal_pages
from app.services.ag_ui_prepared_display import load_prepared_run_displays
from app.services.ag_ui_read_cursor import CursorScope
from app.services.ag_ui_read_pending import CurrentReadInterrupts, read_proven_interrupts
from app.services.ag_ui_read_target import (
    conversation_output_policy,
    resolve_read_target,
    snapshot_required,
)
from app.services.ag_ui_snapshot_approval_decisions import snapshot_approval_decisions
from app.services.ag_ui_snapshot_assembly import AssembledSnapshot, SnapshotAssembly
from app.services.ag_ui_snapshot_display import load_snapshot_display
from app.services.ag_ui_snapshot_history import (
    SnapshotHistory,
    SnapshotMessageRef,
    load_snapshot_history,
)
from app.services.ag_ui_snapshot_journal import SnapshotRunReplay, replay_snapshot_run
from app.services.ag_ui_snapshot_legacy import read_unlinked_legacy_transcript
from app.services.ag_ui_snapshot_legacy_assembly import insert_legacy_transcript
from app.services.ag_ui_snapshot_messages import public_checkpoint_message, public_goal_input
from app.services.ag_ui_snapshot_runs import SnapshotRuns, has_run_added_since, snapshot_runs
from app.services.ag_ui_snapshot_targets import load_completed_root_targets
from app.services.ag_ui_snapshot_widgets import restore_snapshot_widgets
from app.services.ag_ui_tool_continuation_cache import ContinuationCache
from app.services.chat.secrets import collect_conversation_secret_values
from app.services.connection_publish import config_viewable_for
from app.services.partial_model_output import (
    PARTIAL_OUTPUT_KEY,
    PARTIAL_STREAM_ERROR,
    read_partial_output,
)
from app.services.returned_turns import shown_turns
from app.services.tool_connection_waits import snapshot_item, snapshot_waits
from app.team.context import require_derived_read


@dataclass(frozen=True, slots=True)
class _RunEvidence:
    """Keep authorization, progress and ownership after releasing a run's journal transcript."""

    scope: CursorScope | None
    visibility: ChildVisibility
    cursor: str | None
    complete: bool
    child_namespaces: dict[tuple[str, ...], str]
    pending_namespaces: dict[str, tuple[str, ...]]
    unresolved_pending_namespaces: dict[str, tuple[str, ...] | None]
    has_root_todos: bool
    tool_continuations: tuple[ToolContinuation, ...]
    approval_interrupt_owners: dict[str, str | None]
    approval_arguments: dict[str, str] = field(repr=False)
    skill_results: dict[str, SkillOutcome | None]
    input_id: UUID | None

    @classmethod
    def from_replay(cls, replay: SnapshotRunReplay) -> _RunEvidence:
        return cls(
            replay.scope,
            replay.visibility,
            replay.cursor,
            replay.complete,
            replay.child_namespaces,
            replay.pending_namespaces,
            replay.unresolved_pending_namespaces,
            None in replay.todos_by_owner,
            replay.tool_continuations,
            replay.approval_interrupt_owners,
            replay.approval_arguments,
            replay.skill_results if replay.complete else {},
            replay.input_id,
        )


def _message_link(
    conversation: Conversation,
    ref: SnapshotMessageRef,
    message: dict[str, Any],
    runs: SnapshotRuns,
    parent: str | None,
) -> AgUiSnapshotMessageLink:
    saved = ref.message
    raw_id = saved.get("id") if isinstance(saved, dict) else saved.id
    ui_id = str(
        parse_msg_id(
            raw_id if isinstance(raw_id, str) else None, conversation.id, ref.original_index
        )
    )
    owner = runs.message_runs.get(message["id"])
    timestamp = (conversation.message_timestamps or {}).get(ui_id)
    created = None
    if isinstance(timestamp, str):
        with suppress(ValueError):
            created = datetime.fromisoformat(timestamp)
    stop = None
    if message["role"] == "assistant":
        kwargs = (
            saved.get("additional_kwargs") if isinstance(saved, dict) else saved.additional_kwargs
        )
        marker = kwargs.get("moldy_stop") if isinstance(kwargs, dict) else None
        if isinstance(marker, dict) and marker.get("code") == "quota_exceeded":
            with suppress(ValueError):
                stop = SnapshotQuotaStop.model_validate(marker)
    return AgUiSnapshotMessageLink(
        quota_stop=stop,
        message_id=message["id"],
        ui_message_id=ui_id,
        parent_message_id=parent,
        physical_run_id=str(owner) if owner else None,
        run_id=runs.public_ids.get(owner) if owner else None,
        checkpoint_id=ref.checkpoint_id,
        parent_checkpoint_id=ref.parent_checkpoint_id,
        sibling_checkpoint_ids=[] if runs.independent else list(ref.sibling_checkpoint_ids),
        created_at=created,
    )


@dataclass(frozen=True, slots=True)
class _SkippedNotices:
    """Each run's skipped items for its notice, with whether its guard was pinned in
    interrupt mode (3-4), and the subagent refusals each interrupted run held, with the
    runs whose answer may show them, the last resume that continued it first (5)."""

    stored: dict[str, tuple[list[Any], bool]]
    held: list[tuple[tuple[str, ...], list[dict[str, Any]]]]

    def __bool__(self) -> bool:
        return bool(self.stored or self.held)


def _skipped_by_run(runs: Mapping[UUID, ConversationRun]) -> _SkippedNotices:
    stored: dict[str, tuple[list[Any], bool]] = {}
    held: list[tuple[tuple[str, ...], list[dict[str, Any]]]] = []
    for run in runs.values():
        metadata = run.metadata_json or {}
        items = metadata.get(requirements.SKIPPED_KEY)
        if isinstance(items, list) and items:
            stored[str(run.id)] = (items, metadata.get(GUARD_PIN_KEY) is True)
        refused = requirements.held_refusals(metadata)
        if refused:
            held.append((_resume_chain(runs, run), refused))
    return _SkippedNotices(stored, held)


def _retry_wait_shown(waits: list[ToolConnectionWait], run_id: UUID) -> bool:
    """Whether the failed bubble of ``run_id`` shows a retry wait: the one the client picks
    (the active one, else the latest) is active or released. The card flag does not gate
    it: a wait is handled to the end, and its card is the bubble's (2-3, 2-7)."""
    retries = [w for w in waits if w.target_kind == "retry" and w.source_run_id == run_id]
    shown = next((w for w in retries if w.status in ACTIVE_WAITS), None) or (
        retries[-1] if retries else None
    )
    return shown is not None and (shown.status in ACTIVE_WAITS or shown.status == "released")


def _resume_chain(runs: Mapping[UUID, ConversationRun], run: ConversationRun) -> tuple[str, ...]:
    """``run`` and the ended resumes that continued it one after another, the last first."""
    chain = [run]
    while True:
        current = chain[-1]
        resumes = [
            other
            for other in runs.values()
            if other.source == "resume"
            and other.parent_run_id == current.id
            and other.conversation_id == current.conversation_id
            and other.agent_id == current.agent_id
            and other.status not in RUN_ACTIVE_STATUSES
            and other not in chain
        ]
        if not resumes:
            return tuple(str(item.id) for item in reversed(chain))
        chain.append(max(resumes, key=lambda other: other.created_at))


def _public(
    items: object, context: OrgContext, *, can_view_config: requirements.ConfigVisibility
) -> list[dict[str, Any]]:
    return [
        requirements.to_public(
            item, viewer_user_id=context.user_id, can_view_config=can_view_config
        )
        for item in (items if isinstance(items, list) else ())
        if isinstance(item, Mapping)
    ]


def _attach_connection_skipped(
    messages: Sequence[Mapping[str, Any]],
    links: Sequence[AgUiSnapshotMessageLink],
    skipped: _SkippedNotices,
    context: OrgContext,
    *,
    can_view_config: requirements.ConfigVisibility,
) -> None:
    """Show each run's skipped optional tools under its last answer (``to_public``), less
    those whose tools all had a connection substitute when its guard was pinned (3-4).
    The subagent refusals an interrupted run held show once (5): under the answer of the
    last resume that continued it, or else of the nearest run before that one with an
    answer, the interrupted run's own included."""
    if not skipped:
        return
    answers = {
        message["id"]
        for message in messages
        if message.get("role") == "assistant" and message.get("content")
    }
    last: dict[str, AgUiSnapshotMessageLink] = {}
    for link in links:
        if (
            link.physical_run_id is not None
            and link.message_id in answers
            and not link.subagent_run_id
            and not link.parent_tool_call_id
        ):
            last[link.physical_run_id] = link
    shown: dict[str, list[Any]] = {
        run_id: list(items) for run_id, (items, _) in skipped.stored.items()
    }
    for chain, refused in skipped.held:
        target = next((run_id for run_id in chain if run_id in last), None)
        if target is not None:
            shown[target] = requirements.with_refusals(shown.get(target), refused)
    for run_id, link in last.items():
        items = shown.get(run_id) or []
        if run_id in skipped.stored and skipped.stored[run_id][1]:
            items = [
                item
                for item in items
                if not (isinstance(item, Mapping) and requirements.substituted(item))
            ]
        if items:
            link.connection_skipped = _public(items, context, can_view_config=can_view_config)


async def _current_interrupts(
    db: AsyncSession,
    conversation: Conversation,
    context: OrgContext,
    history: SnapshotHistory,
    run: ConversationRun,
    replay: _RunEvidence,
    merged: AssembledSnapshot,
    public_run_id: str,
    secret_values: Collection[str],
) -> tuple[list[Interrupt], CurrentReadInterrupts | None]:
    if run.status != "interrupted" or history.source != "checkpoint":
        return [], None
    checkpoint = await read_proven_interrupts(db, conversation, context, run)
    if checkpoint.checkpoint_id not in (None, *history.lineage_checkpoint_ids):
        raise snapshot_required()
    if not checkpoint.interrupts or checkpoint.checkpoint_id != history.checkpoint_id:
        return [], checkpoint
    owners = dict(replay.child_namespaces)
    if checkpoint.legacy_bindings:
        from app.services.ag_ui_snapshot_legacy_children import restore_legacy_children

        owners.update(
            restore_legacy_children(
                str(conversation.id),
                history,
                merged,
                checkpoint.legacy_bindings,
                public_run_id=public_run_id,
                physical_run_id=run.id,
                secret_values=secret_values,
            )
        )
    managed: dict[tuple[str, ...], str] = {}
    if replay.visibility.bindings:
        from app.services.ag_ui_snapshot_managed_children import restore_managed_children

        managed = await restore_managed_children(
            db,
            conversation=conversation,
            context=context,
            run=run,
            public_run_id=public_run_id,
            history=history,
            merged=merged,
            pending=checkpoint,
            visibility=replay.visibility,
            secret_values=secret_values,
        )
        owners.update(managed)
    items: list[ProtocolInterrupt] = []
    for item in checkpoint.interrupts:
        ident = item["id"]
        native = tuple(item["ns"])
        if (
            ident in replay.unresolved_pending_namespaces
            and ident not in checkpoint.legacy_bindings
            and (native not in managed or replay.unresolved_pending_namespaces[ident] != native)
        ):
            continue
        ns = native or replay.pending_namespaces.get(ident, ())
        items.append(
            ProtocolInterrupt(
                id=ident,
                ns=list(ns),
                value=project_and_redact_protocol_data(
                    "values", item["value"], secret_values=secret_values
                ),
            )
        )
    current_children = {
        row["subagentRunId"]: row
        for row in merged.subagents
        if row.get("physicalRunId") == str(run.id)
    }
    actionable = checkpoint.actionable and len(items) == len(checkpoint.interrupts)
    for item in items:
        if not item["ns"]:
            continue
        child_id = owners.get(tuple(item["ns"]))
        child = current_children.get(child_id) if child_id else None
        if not child or not (child.get("childTaskId") or item["id"] in checkpoint.legacy_child_ids):
            actionable = False
    pending = PendingInterrupts()
    pending.replace_current(
        items,
        resolve_owner=owners.get,
        expires_at=checkpoint.expires_at,
        legacy_child_ids=checkpoint.legacy_child_ids,
        passive=not actionable,
    )
    return pending.public(), checkpoint


def _todos(rows: Sequence[Mapping[str, Any]]) -> list[SnapshotTodo]:
    return [
        SnapshotTodo.model_validate({**row, "id": row.get("id") or f"todo-{i}"})
        for i, row in enumerate(rows, 1)
    ]


async def require_snapshot_policy(
    db: AsyncSession,
    conversation: Conversation,
    context: OrgContext,
    *,
    version: str | None,
    selected_checkpoint: str | None,
) -> None:
    """Bind a completed history response to the freshly authorized branch and policy."""
    if conversation.active_branch_checkpoint_id != selected_checkpoint:
        raise snapshot_required()
    current = await conversation_output_policy(db, conversation, context)
    if version != (current.version if current is not None and current.mode != "off" else None):
        raise snapshot_required()


async def load_ag_ui_snapshot(
    db: AsyncSession,
    conversation: Conversation,
    context: OrgContext,
    *,
    run_id: UUID | None = None,
    public_run_id: str | None = None,
    projection_version: str = "1",
    cursor: str | None = None,
    include_display: bool = False,
    after_checkpoint: str | None = None,
    window: HistoryWindow | None = None,
) -> AgUiSnapshot:
    """Return committed public state at the selected conversation head."""
    if projection_version != "1":
        raise snapshot_required()
    with db.no_autoflush, projection_memo():
        conversation = await require_private_conversation(db, conversation.id, context)
        continuations = ContinuationCache(snapshot_prefixes={})
        access = await shown_turns(db, context, conversation.id, continuations.team)
        without = None if conversation.agent_lifecycle_state == "purged" else access.unshown
        await require_derived_read(db, conversation, without=without)
        policy = await conversation_output_policy(db, conversation, context)
        target = (
            await resolve_read_target(
                db, conversation, context, public_run_id, continuation_cache=continuations
            )
            if public_run_id
            else None
        )
        if target and run_id is not None and (target.run is None or target.run.id != run_id):
            raise resume_not_found()
        requested = target.run.id if target and target.run else run_id
        if after_checkpoint is not None and (
            target is None
            or target.run is None
            or target.run.status != "completed"
            or target.run.is_active
            or target.run.source not in ("start", "chat")
            or target.run.run_source != "CHAT"
            or target.run.parent_run_id is not None
            or target.artifacts
            or target.widget_bindings
            or conversation.source != "ui"
            or conversation.agent_lifecycle_state == "purged"
        ):
            raise snapshot_required()
        selection = conversation.active_branch_checkpoint_id
        secrets = await collect_conversation_secret_values(db, conversation, context)
        continuations.snapshot_secrets = frozenset(secrets)
        history = await load_snapshot_history(
            db,
            conversation,
            context,
            secret_values=secrets,
            after_checkpoint=after_checkpoint,
            without=without,
        )
        entries = [
            (ref, message)
            for ref in history.messages
            if (message := public_checkpoint_message(ref, conversation.id, secret_values=secrets))
            is not None
        ]
        runs = await snapshot_runs(
            db,
            conversation,
            context,
            history,
            [message["id"] for _, message in entries],
            run_id=requested,
        )
        denied = access.denied
        retained_question_runs: set[UUID] = set()
        if denied:
            if requested in denied:
                raise resume_not_found()
            if any(row["id"] not in runs.message_runs for _, row in entries):
                raise snapshot_required()
            entries = [
                (ref, row)
                for ref, row in entries
                if runs.message_runs[row["id"]] not in denied
                or (
                    runs.message_runs[row["id"]] in access.questions
                    and row["role"] == "user"
                    and row.get("name") in (None, STEER_AUTHOR)
                )
            ]
            retained_question_runs = (
                access.questions
                & runs.branch_verified
                & {runs.message_runs[row["id"]] for _, row in entries if row["role"] == "user"}
            )
            runs = replace(
                runs,
                candidates=[r for r in runs.candidates if r.id not in denied],
                message_runs={
                    k: v
                    for k, v in runs.message_runs.items()
                    if v not in denied or v in access.questions
                },
                branch_verified=runs.branch_verified - denied,
                public_ids={k: v for k, v in runs.public_ids.items() if k not in denied},
            )
            history = replace(history, messages=tuple(ref for ref, _ in entries), todos=())
        continuations.non_delegating.update(
            (context.tenant_id, conversation.id, owner) for owner in history.non_delegating
        )
        all_entries = entries
        candidates = runs.candidates
        if (
            window is not None
            and include_display
            and not requested
            and not public_run_id
            and after_checkpoint is None
            and conversation.source == "ui"
            and history.source == "checkpoint"
            and not history.has_branches
            and history.checkpoint_id
            and (policy is None or policy.mode == "off")
        ):
            entries, candidates = window.select(entries, runs)
        if after_checkpoint is not None:
            origin = next(
                (
                    i
                    for i, checkpoint in enumerate(history.lineage_checkpoint_ids)
                    if history.checkpoint_run_ids.get(checkpoint) == requested
                ),
                None,
            )
            if (
                not candidates
                or candidates[-1].id != requested
                or any(run.is_active for run in candidates)
                or origin is None
                or (history.lineage_checkpoint_ids[origin - 1] if origin else "")
                != after_checkpoint
                or len(history.messages) != 2
                or [message["role"] for _, message in entries] != ["user", "assistant"]
                or any(
                    message.get("toolCalls")
                    or not ref.checkpoint_id
                    or history.checkpoint_run_ids.get(ref.checkpoint_id) != requested
                    for ref, message in entries
                )
            ):
                raise snapshot_required()
            candidates = candidates[-1:]
        linked = []
        idless_checkpoint_ids: set[str] = set()
        parent = None
        queue_owners = {run.id: run.metadata_json for run in candidates if run.source != "resume"}
        for ref, message in entries:
            owner = runs.message_runs.get(message["id"])
            if owner:
                message = public_goal_input(message, queue_owners.get(owner))
            linked.append((message, _message_link(conversation, ref, message, runs, parent)))
            saved = ref.message
            raw_id = saved.get("id") if isinstance(saved, dict) else saved.id
            if not raw_id and ref.checkpoint_id in history.checkpoint_run_ids:
                idless_checkpoint_ids.add(message["id"])
            if message["role"] in ("user", "assistant"):
                parent = message["id"]
        assembly = SnapshotAssembly(
            linked,
            include_legacy_users=history.source == "legacy",
            require_run_link=runs.independent,
            idless_checkpoint_ids=idless_checkpoint_ids,
            thread_id=str(conversation.id),
        )
        sealed_messages: dict[tuple[str, str], str] = {}
        if policy and policy.surface == "web_chat" and history.source == "checkpoint":
            for ref, row in entries:
                owner = runs.message_runs.get(row["id"])
                if (
                    ref.checkpoint_id
                    and owner in runs.branch_verified
                    and row.get("toolCalls")
                    and row.get("role") == "assistant"
                    and isinstance(row.get("content"), str)
                ):
                    sealed_messages[str(owner), row["id"]] = row["content"]
        accepted: dict[UUID, ConversationRun] = {}
        evidence: dict[UUID, _RunEvidence] = {}
        completed_roots = await load_completed_root_targets(
            db, conversation, context, candidates, runs.public_ids
        )
        if after_checkpoint is not None and requested not in completed_roots:
            raise snapshot_required()
        prepared = await load_prepared_run_displays(db, conversation, completed_roots, secrets)
        completed_pages = await read_completed_journal_pages(
            db,
            conversation=conversation,
            physical_run_ids=completed_roots.keys() - prepared.keys(),
            secret_values=secrets,
        )
        for run in candidates:
            replay = prepared.pop(run.id, None) or await replay_snapshot_run(
                db,
                conversation=conversation,
                context=context,
                run=run,
                public_id=runs.public_ids[run.id],
                parent_public_id=None,
                secret_values=secrets,
                completed_root=completed_roots.get(run.id),
                initial_page=completed_pages.pop(run.id, None),
                continuation_cache=continuations,
            )
            anchored = run.id in runs.branch_verified
            if not anchored and not assembly.has_root_match(
                replay, run.id, public_run_id=runs.public_ids[run.id]
            ):
                continue
            assembly.add_run(
                run.id, runs.public_ids[run.id], replay, restrict_to_checkpoint=not anchored
            )
            if anchored:
                for mid, body in replay.sealed_messages.items():
                    sealed_messages[str(run.id), mid] = body
            accepted[run.id] = run
            evidence[run.id] = _RunEvidence.from_replay(replay)
        full_runs = {key: run for key, run in accepted.items() if key in runs.branch_verified}
        if requested is not None and requested not in full_runs:
            raise resume_not_found()
        merged = assembly.finish()
        if history.source == "legacy" and not runs.independent:
            old = await read_unlinked_legacy_transcript(
                db, conversation, context, source=history.source, secret_values=secrets
            )
            merged = insert_legacy_transcript(merged, old, accepted)
        started = {str(run.id): run.created_at for run in accepted.values()}
        unconfirmed = {
            str(run.id)
            for run in full_runs.values()
            if run.status == "failed" and run.error_code == "recovery_effect_unconfirmed"
        }
        answers = {m["id"] for m in merged.messages if m.get("role") == "assistant"}
        for link in merged.message_links:
            if (
                link.physical_run_id in unconfirmed
                and link.message_id in answers
                and not link.subagent_run_id
                and not link.parent_tool_call_id
            ):
                link.unconfirmed_effect = True
            if link.created_at is None and link.physical_run_id:
                link.created_at = started.get(link.physical_run_id)
        latest = next(reversed(full_runs.values()), None)
        chosen = full_runs.get(requested) if requested is not None else latest
        queued = target is not None and target.run is None
        active = next(
            (
                r
                for r in reversed(full_runs.values())
                if r.is_active and r.status in RUN_ACTIVE_STATUSES
            ),
            None,
        )
        if queued:
            active = None
        observed_status = {key: (r.status, r.is_active) for key, r in accepted.items()}
        pending, pending_proof = (
            await _current_interrupts(
                db,
                conversation,
                context,
                history,
                latest,
                evidence[latest.id],
                merged,
                runs.public_ids[latest.id],
                secrets,
            )
            if latest
            else ([], None)
        )
        failed = chosen if chosen and chosen.status in {"failed", "stale"} and not queued else None
        error_code = partial = None
        if failed:
            terminal = run_terminal_event(
                str(conversation.id),
                runs.public_ids[failed.id],
                failed.status,
                PendingInterrupts(),
                error_code=failed.error_code,
            )
            if isinstance(terminal, RunErrorEvent):
                error_code = terminal.code
            if error_code == PARTIAL_STREAM_ERROR:
                partial = read_partial_output(
                    (failed.metadata_json or {}).get(PARTIAL_OUTPUT_KEY), secrets
                )
        root_todos = merged.todos_by_owner.get(None, [])
        known_checkpoints = {
            key for key, owner in history.checkpoint_run_ids.items() if owner in accepted
        }
        leaf_allowed = (
            not runs.independent and not access.returned
        ) or history.checkpoint_id in known_checkpoints
        if active and not evidence[active.id].has_root_todos:
            owner = history.checkpoint_run_ids.get(history.checkpoint_id or "")
            same_run = (
                owner is not None and runs.public_ids.get(owner) == runs.public_ids[active.id]
            )
            root_todos = (
                list(history.todos)
                if same_run and history.source != "legacy" and leaf_allowed
                else []
            )
        elif not active and history.source != "legacy" and leaf_allowed and not denied:
            root_todos = list(history.todos)
        if runs.independent or access.returned:
            for link in merged.message_links:
                if link.checkpoint_id not in known_checkpoints:
                    link.checkpoint_id = None
                if link.parent_checkpoint_id not in known_checkpoints:
                    link.parent_checkpoint_id = None
        card = requirements.card_enabled()
        skipped = _skipped_by_run(accepted if card else {})
        waits = await snapshot_waits(db, context, conversation.id)
        if denied:
            waits = [w for w in waits if w.source_run_id not in denied]
        failed_connection = (
            (failed.metadata_json or {}).get(requirements.CONNECTION_KEY)
            if failed and (card or _retry_wait_shown(waits, failed.id))
            else None
        )
        viewable = (
            await config_viewable_for(db, context, conversation.agent_id)
            if skipped or failed_connection or any(wait.requirements for wait in waits)
            else False
        )
        _attach_connection_skipped(
            merged.messages, merged.message_links, skipped, context, can_view_config=viewable
        )
        connection = (
            {"requirements": _public(failed_connection, context, can_view_config=viewable)}
            if failed_connection
            else None
        )
        children = []
        for row in merged.subagents:
            row = dict(row)
            child_id = row["subagentRunId"]
            row["interruptIds"] = []
            row.pop("legacyInterruptAccess", None)
            row["todos"] = _todos(merged.todos_by_owner.get(child_id, []))
            if latest and row.get("physicalRunId") == str(latest.id):
                slots = [item for item in pending if item.subagent_run_id == child_id]
                if slots:
                    row["status"] = "interrupted"
                    row["interruptIds"] = [item.id for item in slots]
                    row["legacyInterruptAccess"] = any(
                        (item.metadata or {}).get("moldy", {}).get("legacyInterruptAccess") is True
                        for item in slots
                    )
            children.append(row)
        approval_issuances: dict[str, ApprovalIssuance] = {}
        decisions = await snapshot_approval_decisions(
            db,
            conversation=conversation,
            context=context,
            history=history,
            merged=merged,
            runs=full_runs,
            public_run_ids=runs.public_ids,
            visibility={ident: evidence[ident].visibility for ident in full_runs},
            continuations={ident: evidence[ident].tool_continuations for ident in full_runs},
            interrupt_owners={
                ident: evidence[ident].approval_interrupt_owners for ident in full_runs
            },
            issuances=approval_issuances,
            skill_results={ident: evidence[ident].skill_results for ident in full_runs},
            approval_arguments={ident: evidence[ident].approval_arguments for ident in full_runs},
        )
        display = (
            await load_snapshot_display(db, conversation, context, history, all_entries)
            if include_display
            else None
        )

        if display is not None and denied:
            if display.latest_run and display.latest_run.id in denied:
                display.latest_run = None
                display.assistant_edit = None
            if display.active_run and display.active_run.id in denied:
                display.active_run = None
        if display is not None and entries is not all_entries:
            visible_ids = {message["id"] for _, message in entries}
            display = display.model_copy(
                update={
                    "messages": [
                        row for row in display.messages if row.runtime_message_id in visible_ids
                    ]
                }
            )

        async def verify_read_scope() -> dict[UUID, frozenset[tuple[str, str]]]:
            continuations.snapshot_prefixes = {}
            current = await require_private_conversation(db, conversation.id, context)
            try:
                await require_derived_read(db, current, without=without)
            except NotFoundError:
                raise snapshot_required() from None
            if await collect_conversation_secret_values(db, current, context) != secrets:
                raise snapshot_required()
            if current.active_branch_checkpoint_id != selection:
                raise snapshot_required()
            final_roots = await load_completed_root_targets(
                db,
                current,
                context,
                (r for r in accepted.values() if r.id in completed_roots),
                runs.public_ids,
            )
            widget_bindings: dict[UUID, frozenset[tuple[str, str]]] = {}
            for ident, recovered in evidence.items():
                final_target = final_roots.get(ident) or await resolve_read_target(
                    db, current, context, runs.public_ids[ident], continuation_cache=continuations
                )
                final_run = final_target.run
                if (
                    final_target.scope != recovered.scope
                    or final_target.input_id != recovered.input_id
                    or final_run is None
                    or (final_run.status, final_run.is_active) != observed_status[ident]
                ):
                    raise snapshot_required()
                if final_target.widget_bindings:
                    widget_bindings[ident] = final_target.widget_bindings
            if queued and target and public_run_id:
                latest_target = await resolve_read_target(
                    db, current, context, public_run_id, continuation_cache=continuations
                )
                if latest_target.run is not None or (
                    latest_target.input_status,
                    latest_target.revision,
                    latest_target.position,
                ) != (target.input_status, target.revision, target.position):
                    raise snapshot_required()
            if pending_proof is not None and latest:
                fresh = await read_proven_interrupts(db, current, context, latest)
                if fresh != pending_proof or (
                    not fresh.interrupts and await has_run_added_since(db, current, context, runs)
                ):
                    raise snapshot_required()
            return widget_bindings

        if policy is None or policy.mode == "off":
            restore_snapshot_widgets(
                conversation_id=conversation.id,
                history=history,
                merged=merged,
                public_run_ids={ident: runs.public_ids[ident] for ident in full_runs},
                widget_bindings=await verify_read_scope(),
            )
        watermark = None
        if chosen and not queued and chosen.id not in merged.unreliable_run_ids:
            recovered = evidence[chosen.id]
            if recovered.complete:
                watermark = recovered.cursor
        if after_checkpoint is not None and (
            watermark is None
            or children
            or pending
            or decisions
            or [m["role"] for m in merged.messages if m["role"] != "activity"]
            != ["user", "assistant"]
            or display is None
            or display.active_run is not None
            or display.latest_run is None
            or display.latest_run.id != requested
        ):
            raise snapshot_required()
        snapshot = AgUiSnapshot.model_validate(
            {
                "threadId": str(conversation.id),
                "checkpointId": history.checkpoint_id if leaf_allowed else None,
                "activeTipMessageId": merged.active_tip_message_id,
                "runId": (
                    public_run_id if queued else runs.public_ids[chosen.id] if chosen else None
                ),
                "runStatus": target.input_status
                if queued and target
                else chosen.status
                if chosen
                else None,
                "selectedPhysicalRunId": str(chosen.id) if chosen and not queued else None,
                "latestPhysicalRunId": str(latest.id) if latest else None,
                "activeRunId": runs.public_ids[active.id] if active else None,
                "physicalRunId": str(active.id) if active else None,
                "interruptRunId": runs.public_ids[latest.id] if pending and latest else None,
                "physicalInterruptRunId": str(latest.id) if pending and latest else None,
                "inputId": str(target.input_id) if target and target.input_id else None,
                "inputStatus": target.input_status if target else None,
                "inputRevision": target.revision if target else None,
                "queueStatus": target.input_status if target else None,
                "position": target.position if target else None,
                "failedPhysicalRunId": str(failed.id) if failed else None,
                "errorCode": error_code,
                "connection": connection,
                "connectionWaits": [
                    snapshot_item(wait, context, can_view_config=viewable) for wait in waits
                ],
                "partialOutput": partial,
                "messages": merged.messages,
                "messageLinks": merged.message_links,
                "interrupts": pending,
                "approvalDecisions": decisions,
                "subagents": children,
                "todos": _todos(root_todos),
                "cursor": watermark,
                "display": display,
            }
        )
        if policy is not None and policy.mode != "off":
            verified_ids = {
                str(conversation.id),
                *map(str, accepted),
                *map(str, retained_question_runs),
                *verified_display_run_ids(display),
            }
            verified_checkpoints = set(history.lineage_checkpoint_ids)
            if conversation.agent_id is not None:
                verified_ids.add(str(conversation.agent_id))
            for run in accepted.values():
                verified_ids.update(str(item) for item in (run.agent_id, run.parent_run_id) if item)
            for ref in history.messages:
                verified_checkpoints.update(ref.sibling_checkpoint_ids)
            if target and target.input_id:
                verified_ids.add(str(target.input_id))
            from langchain_core.messages import HumanMessage

            from app.schemas.conversation_graph_input import public_steer_metadata
            from app.services.ag_ui_history_input_ids import (
                verified_retained_question_ids,
                verified_steer_ids,
            )

            retained = [
                (row["id"], owner, row["content"])
                for ref, row in entries
                if retained_question_runs
                and history.source == "checkpoint"
                and isinstance(ref.message, HumanMessage)
                and not public_steer_metadata(ref.message.response_metadata)
                and not ref.message.name
                and ref.message.id == row["id"]
                and row["role"] == "user"
                and not row.get("name")
                and isinstance(row.get("content"), str)
                and ref.message.content == row["content"]
                and (owner := runs.message_runs.get(row["id"])) is not None
                and owner in retained_question_runs
            ]
            retained_ids = await verified_retained_question_ids(
                db, context, conversation.id, retained
            )

            steer_ids = await verified_steer_ids(
                db,
                context,
                conversation.id,
                {
                    ref.message.id
                    for ref in history.messages
                    if isinstance(ref.message, HumanMessage)
                    and ref.message.id
                    and public_steer_metadata(ref.message.response_metadata)
                },
            )
            snapshot = await protect_snapshot(
                snapshot,
                policy,
                unfinished_run_ids={
                    str(run.id) for run in accepted.values() if run.status != "completed"
                },
                base_checkpoint=after_checkpoint,
                verified_server_ids=verified_ids,
                approval_issuances=approval_issuances,
                sealed_messages=sealed_messages,
                verified_checkpoint_ids=verified_checkpoints,
                secret_values=secrets,
                verified_input_ids=steer_ids
                | retained_ids
                | {
                    str(recovered.input_id)
                    for physical, recovered in evidence.items()
                    if recovered.input_id
                    and runs.message_runs.get(str(recovered.input_id)) == physical
                },
                authorized_children={
                    (str(physical), public_subagent_id(str(conversation.id), namespace))
                    for physical, recovered in evidence.items()
                    for namespace in (
                        recovered.visibility.namespaces
                        | (
                            recovered.child_namespaces.keys()
                            if recovered.visibility.allow_legacy_details
                            else set()
                        )
                    )
                    if namespace
                },
            )
            await verify_read_scope()
            if retained_ids != await verified_retained_question_ids(
                db, context, conversation.id, retained
            ):
                raise snapshot_required()
            snapshot.output_policy_version = policy.version
        if include_display and not runs.independent:
            from app.services.ag_ui_reference_labels import restore_labels

            proven = {
                input_id: run
                for rid, run in full_runs.items()
                if (input_id := evidence[rid].input_id)
                and runs.message_runs.get(str(input_id)) == rid
            }
            protected = bool(policy and policy.mode != "off" and policy.surface == "web_chat")
            if history.source == "checkpoint" and (
                protected
                or any(
                    (r.metadata_json or {}).get("moldy_selection_input") for r in proven.values()
                )
            ):
                from app.services.ag_ui_agent_results import restore_agent_results

                await restore_agent_results(
                    db,
                    context,
                    conversation,
                    snapshot,
                    history.messages,
                    runs.message_runs,
                    full_runs,
                    secrets,
                    proven=proven,
                    protected=protected,
                )
            await restore_labels(db, context, conversation, snapshot, proven, secrets)
        if access != await shown_turns(db, context, conversation.id, continuations.team):
            raise snapshot_required()
        return snapshot
