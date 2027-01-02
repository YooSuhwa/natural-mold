"""Recheck result-bearing turns and their continuations under the current reader."""

import time
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Row, Uuid, cast, false, null, select, true, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.authz.conversation_input_scope import input_bound_to_run
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.conversation_steer_scope import steer_owned_by
from app.authz.independent_job_history import readable_job_conversations
from app.authz.moldy_lineage import predecessors
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.conversation_reference.lineage import KEY
from app.conversation_runs.sources import SUBAGENT_RESULT
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput as Input
from app.models.conversation_run_steer import ConversationRunSteer as Steer
from app.models.moldy import MoldyContext
from app.models.team import Split, Team
from app.team.sources import refers
from app.team.withdrawn import told, unshown


@dataclass(frozen=True)
class ReturnedTurns:
    receipts: set[UUID]
    denied: set[UUID]
    questions: set[UUID]

    def readable(self, run_id: UUID) -> list[str]:
        return sorted(str(rid) for rid in self.receipts - self.denied - {run_id})


@dataclass(frozen=True)
class ShownTurns(ReturnedTurns):
    """``denied`` also has the runs that may rest on ``unshown``: the one that first read it and
    all that did not leave it out. ``questions`` has those whose question the person still sees."""

    unshown: frozenset[UUID] = frozenset()
    """What the team of the chat said and the person may not read now."""
    returned: frozenset[UUID] = frozenset()
    """The runs that a result denies, whose place in the chat may not be gone on from either."""


@dataclass(slots=True)
class TeamCheck:
    """What a reader found unreadable a moment ago, so a stream does not ask for every frame."""

    found: dict[UUID, UUID | None] | None = None
    until: float = 0.0


_CHECK_SECONDS = 5.0
UNSHOWN_WAIT = "authority_revoked"


def may_hide(conversation_id: UUID | InstrumentedAttribute[UUID]) -> ColumnElement[bool]:
    """For a query that is sent anyway, so ``shown_turns`` is asked only where it can matter."""
    team = select(Team.id).where(Team.conversation_id == conversation_id).exists()
    return team | refers(conversation_id)


async def returned_turns(
    db: AsyncSession, context: OrgContext, conversation_id: UUID
) -> ReturnedTurns:
    turns = await _turns(db, context, conversation_id, None)
    return ReturnedTurns(turns.receipts, turns.denied, turns.questions)


async def shown_turns(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, check: TeamCheck | None = None
) -> ShownTurns:
    """``returned_turns`` for the screen of the person, who may not read all that the team of the
    chat said either. Nothing is stored: when the right comes back, it is seen again. Only what
    was said before an agent's own team permission was turned off stays out, on again or not."""
    return await _turns(db, context, conversation_id, check or TeamCheck())


async def _turns(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, check: TeamCheck | None
) -> ShownTurns:
    prior = predecessors(context, conversation_id).with_only_columns(
        MoldyContext.execution_conversation_id, maintain_column_froms=True
    )
    ids = [conversation_id, *await db.scalars(prior)]
    scope = (ConversationRun.conversation_id.in_(ids), private_run_predicate(context))
    inputs = (
        select(false(), Input.run_id, Input.sender_task_id, Input.sender_conversation_id)
        .join(ConversationRun, input_bound_to_run())
        .where(
            *scope,
            Input.conversation_id == ConversationRun.conversation_id,
            Input.source == SUBAGENT_RESULT,
        )
    )
    steers = (
        select(false(), Steer.run_id, Steer.sender_task_id, Steer.sender_conversation_id)
        .join(ConversationRun, ConversationRun.id == Steer.run_id)
        .where(
            *scope,
            Steer.conversation_id == ConversationRun.conversation_id,
            steer_owned_by(context.user_id),
            Steer.source == SUBAGENT_RESULT,
            (Steer.status == "applied") | Steer.delivery_started_at.is_not(None),
        )
    )
    returned = select(Split.team_id).where(Split.state == "returned")
    teams = select(true(), Team.id, cast(null(), Uuid), cast(null(), Uuid)).where(
        Team.conversation_id == conversation_id,
        private_scope_predicate(Team, context),
        (Team.sequence > 0) | Team.id.in_(returned),
    )
    readers = select(true(), ConversationRun.id, cast(null(), Uuid), cast(null(), Uuid)).where(
        ConversationRun.conversation_id == conversation_id,
        private_run_predicate(context),
        ConversationRun.metadata_json[KEY].as_string().is_not(None),
    )
    with db.no_autoflush:
        found = await db.execute(union_all(inputs, steers, *([teams, readers] if check else [])))
        rows, others = [], []
        for from_others, ident, task, child in found:
            if from_others:
                others.append(ident)
            else:
                rows.append((ident, task, child))
        hidden = await _unshown(db, context, conversation_id, others, check) if others else {}
        if not rows and not hidden:
            return ShownTurns(set(), set(), set())
        jobs = {task for _, task, _ in rows if task}
        allowed = (
            await readable_job_conversations(db, context, job_ids=jobs, propagate_outage=True)
            if rows
            else {}
        )
        denied = {
            run for run, task, child in rows if not task or not child or allowed.get(task) != child
        }
        receipts = {run for run, _, _ in rows}
        if not denied and not hidden:
            return ShownTurns(receipts, set(), set())
        runs = (
            await db.execute(
                select(
                    ConversationRun.id,
                    ConversationRun.parent_run_id,
                    ConversationRun.source,
                    ConversationRun.created_at,
                    ConversationRun.metadata_json,
                    ConversationRun.is_active,
                    ConversationRun.last_event_id,
                    ConversationRun.conversation_id,
                ).where(*scope)
            )
        ).all()
        earliest = min((r.created_at for r in runs if r.id in denied), default=None)
        questions: set[UUID] = set()
        edges: dict[UUID, set[str]] = {}
        for run in runs:
            rid, meta = run.id, run.metadata_json
            refs = edges[rid] = {str(run.parent_run_id)} if run.parent_run_id else set()
            if not meta or not (meta.get("moldy_platform_read") or meta.get("moldy_result_notice")):
                continue
            sources = meta.get("moldy_return_sources")
            if isinstance(sources, list) and all(isinstance(v, str) for v in sources):
                refs.update(sources)
            elif earliest is not None and run.created_at >= earliest:
                denied.add(rid)
            if (
                run.source == "chat"
                and not run.parent_run_id
                and rid not in receipts
                and not meta.get("inbox_source")
            ):
                questions.add(rid)
        _spread(denied, edges)
        by_result = frozenset(denied)
        mine = [run for run in runs if run.conversation_id == conversation_id]
        for item, first in hidden.items():
            denied |= told(mine, item, first)
        _spread(denied, edges)
        questions |= {run.id for run in mine if run.id not in by_result and _asks(run)} - receipts
        return ShownTurns(receipts, denied, questions & denied, frozenset(hidden), by_result)


async def end_unshown_wait(db: AsyncSession, context: OrgContext, run: ConversationRun) -> bool:
    """End, without a decision, the wait of a ``run`` that the person cannot see any more.

    Nobody can settle it from the chat, so a new question would never be taken.
    """
    from app.approvals.service import now
    from app.services.conversation_run_steers import review_held_steers
    from app.services.execution_contract.admission import request_for_run
    from app.services.execution_contract.operations import cancel_plans
    from app.team.lifecycle import close_request

    if run.id not in (await shown_turns(db, context, run.conversation_id)).denied:
        return False
    run.error_code = UNSHOWN_WAIT
    asked = await db.scalars(
        select(ApprovalRequest)
        .where(ApprovalRequest.run_id == run.id, ApprovalRequest.status == "pending")
        .order_by(ApprovalRequest.id)
        .with_for_update()
    )
    waits = {run.interrupt_id} if run.interrupt_id else set()
    for row in asked:
        row.status, row.decided_at = "canceled", now()
        waits.add(row.interrupt_id)
    for interrupt_id in sorted(waits):
        await review_held_steers(db, run.id, interrupt_id)
    request = await request_for_run(db, run.id)
    if request is not None and request.state == "waiting":
        await close_request(db, request.request_id, "failed", origin=request.origin_request_id)
        await cancel_plans(db, request.request_id)
        request.state = "failed"
    await db.flush()
    return True


async def _unshown(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    others: Collection[UUID],
    check: TeamCheck | None,
) -> dict[UUID, UUID | None]:
    check = check or TeamCheck()
    if check.found is None or time.monotonic() >= check.until:
        check.found = await unshown(db, context, conversation_id, others)
        check.until = time.monotonic() + _CHECK_SECONDS
    return check.found


def _spread(denied: set[UUID], edges: Mapping[UUID, set[str]]) -> None:
    """Add the runs that went on from one that is ``denied``."""
    while True:
        keys = {str(rid) for rid in denied}
        extra = {rid for rid, refs in edges.items() if refs & keys} - denied
        if not extra:
            return
        denied.update(extra)


def _asks(run: Row[Any]) -> bool:
    """Whether the person asked it, not the chat itself or its team."""
    from app.services.conversation_goal_worker import INPUT_KEY
    from app.team.activation import ACTIVATION
    from app.team.parking import RESUME

    meta = run.metadata_json or {}
    return run.source in ("chat", "start", "edit") and not any(
        map(meta.get, (INPUT_KEY, ACTIVATION, RESUME, "inbox_source"))
    )


async def withdrawn_result_runs(
    db: AsyncSession, context: OrgContext, conversation_id: UUID
) -> set[UUID]:
    return (await returned_turns(db, context, conversation_id)).denied
