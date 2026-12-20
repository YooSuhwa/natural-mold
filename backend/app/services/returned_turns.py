"""Recheck result-bearing turns and their continuations under the current reader."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_input_scope import input_bound_to_run
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.conversation_steer_scope import steer_owned_by
from app.authz.independent_job_history import readable_job_conversations
from app.authz.moldy_lineage import predecessors
from app.authz.org_context import OrgContext
from app.conversation_runs.sources import SUBAGENT_RESULT
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput as Input
from app.models.conversation_run_steer import ConversationRunSteer as Steer
from app.models.moldy import MoldyContext


@dataclass(frozen=True)
class ReturnedTurns:
    receipts: set[UUID]
    denied: set[UUID]
    questions: set[UUID]

    def readable(self, run_id: UUID) -> list[str]:
        return sorted(str(rid) for rid in self.receipts - self.denied - {run_id})


async def returned_turns(
    db: AsyncSession, context: OrgContext, conversation_id: UUID
) -> ReturnedTurns:
    prior = predecessors(context, conversation_id).with_only_columns(
        MoldyContext.execution_conversation_id, maintain_column_froms=True
    )
    ids = [conversation_id, *await db.scalars(prior)]
    scope = (ConversationRun.conversation_id.in_(ids), private_run_predicate(context))
    inputs = (
        select(Input.run_id, Input.sender_task_id, Input.sender_conversation_id)
        .join(ConversationRun, input_bound_to_run())
        .where(
            *scope,
            Input.conversation_id == ConversationRun.conversation_id,
            Input.source == SUBAGENT_RESULT,
        )
    )
    steers = (
        select(Steer.run_id, Steer.sender_task_id, Steer.sender_conversation_id)
        .join(ConversationRun, ConversationRun.id == Steer.run_id)
        .where(
            *scope,
            Steer.conversation_id == ConversationRun.conversation_id,
            steer_owned_by(context.user_id),
            Steer.source == SUBAGENT_RESULT,
            (Steer.status == "applied") | Steer.delivery_started_at.is_not(None),
        )
    )
    with db.no_autoflush:
        rows = (await db.execute(union_all(inputs, steers))).all()
        if not rows:
            return ReturnedTurns(set(), set(), set())
        jobs = {task for _, task, _ in rows if task}
        allowed = await readable_job_conversations(db, context, job_ids=jobs, propagate_outage=True)
        denied = {
            run for run, task, child in rows if not task or not child or allowed.get(task) != child
        }
        receipts = {run for run, _, _ in rows}
        if not denied:
            return ReturnedTurns(receipts, set(), set())
        runs = (
            await db.execute(
                select(
                    ConversationRun.id,
                    ConversationRun.parent_run_id,
                    ConversationRun.source,
                    ConversationRun.created_at,
                    ConversationRun.metadata_json,
                ).where(*scope)
            )
        ).all()
        earliest = min(r.created_at for r in runs if r.id in denied)
        questions: set[UUID] = set()
        edges: dict[UUID, set[str]] = {}
        for rid, parent, source, created, meta in runs:
            refs = edges[rid] = {str(parent)} if parent else set()
            if not meta or not (meta.get("moldy_platform_read") or meta.get("moldy_result_notice")):
                continue
            sources = meta.get("moldy_return_sources")
            if isinstance(sources, list) and all(isinstance(v, str) for v in sources):
                refs.update(sources)
            elif created >= earliest:
                denied.add(rid)
            if (
                source == "chat"
                and not parent
                and rid not in receipts
                and not meta.get("inbox_source")
            ):
                questions.add(rid)
        while True:
            keys = {str(rid) for rid in denied}
            extra = {rid for rid, refs in edges.items() if refs & keys} - denied
            if not extra:
                return ReturnedTurns(receipts, denied, questions & denied)
            denied.update(extra)


async def withdrawn_result_runs(
    db: AsyncSession, context: OrgContext, conversation_id: UUID
) -> set[UUID]:
    return (await returned_turns(db, context, conversation_id)).denied
