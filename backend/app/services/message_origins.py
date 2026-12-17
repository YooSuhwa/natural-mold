from uuid import UUID, uuid5

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.chat_steer_model_delivery import steer_message_id
from app.agent_runtime.run_recovery_checkpoint import recoverable_input_id
from app.authz.conversation_input_scope import owned_input_predicate
from app.authz.conversation_scope import load_private_conversation
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.authz.trigger_scope import personal_trigger_predicate
from app.conversation_runs.sources import AGENT_SOURCES
from app.models.agent import Agent
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.independent_chat_job import IndependentChatJob


class Origin(BaseModel):
    source: str
    title: str | None = None
    sender: str | None = None
    recipient: str | None = None
    message_id: str | None = None
    conversation_id: UUID | None = None
    agent_id: UUID | None = None
    trigger_id: UUID | None = None
    run_id: UUID | None = None


def schedule_input_id(run: UUID) -> str:
    return str(uuid5(run, "moldy.schedule.input.v1"))


async def message_origins(
    db: AsyncSession, conversation: Conversation, ctx: OrgContext
) -> dict[str, Origin]:
    output: dict[str, Origin] = {}
    run = AgentTriggerRun
    schedules = await db.execute(
        select(run, AgentTrigger.name)
        .join(AgentTrigger, AgentTrigger.id == run.trigger_id)
        .join(ConversationRun, ConversationRun.id == run.conversation_run_id)
        .where(
            run.conversation_id == conversation.id,
            run.user_id == ctx.user_id,
            run.tenant_id == ctx.tenant_id,
            run.agent_id == conversation.agent_id,
            AgentTrigger.agent_id == conversation.agent_id,
            personal_trigger_predicate(ctx),
            ConversationRun.conversation_id == conversation.id,
            private_scope_predicate(ConversationRun, ctx),
            ConversationRun.run_source == "TRIGGER",
            run.source.in_(("scheduled", "run_now")),
        )
    )
    for entry, name in schedules:
        output[schedule_input_id(entry.id)] = Origin(
            source=entry.source, title=name, trigger_id=entry.trigger_id, run_id=entry.id
        )

    refs: dict[str, tuple[str, UUID]] = {}
    job = await db.scalar(
        select(IndependentChatJob).where(
            IndependentChatJob.child_conversation_id == conversation.id,
            private_scope_predicate(IndependentChatJob, ctx),
            IndependentChatJob.origin == "agent",
        )
    )
    if job:
        refs[str(job.request_id)] = ("delegation", job.parent_conversation_id)
    results: dict[str, tuple[UUID, UUID]] = {}

    def remember(mid: str, delivery: ConversationRunInput | ConversationRunSteer) -> None:
        if not delivery.sender_conversation_id:
            return
        if delivery.source == "subagent_result":
            if not delivery.sender_task_id or not delivery.sender_run_id:
                return
            results[mid] = (delivery.sender_task_id, delivery.sender_run_id)
        refs[mid] = (delivery.source, delivery.sender_conversation_id)

    queued = ConversationRunInput
    for row in await db.scalars(
        select(queued).where(
            queued.conversation_id == conversation.id,
            owned_input_predicate(ctx),
            queued.source.in_(AGENT_SOURCES),
            queued.run_id.is_not(None),
        )
    ):
        if not row.sender_conversation_id or not row.run_id:
            continue
        msgs = row.input_payload.get("messages")
        if isinstance(msgs, list) and len(msgs) == 1 and isinstance(msgs[0], dict):
            mid = msgs[0].get("id")
            remember(str(mid or row.id), row)
            if not mid:
                remember(recoverable_input_id(row.run_id), row)
    steer = ConversationRunSteer
    for item in await db.scalars(
        select(steer).where(
            steer.conversation_id == conversation.id,
            private_scope_predicate(steer, ctx),
            steer.source.in_(AGENT_SOURCES),
            steer.delivery_started_at.is_not(None),
        )
    ):
        if item.sender_conversation_id:
            remember(steer_message_id(item.id), item)
    if not refs:
        return output
    verified: dict[tuple[UUID, UUID, UUID], str | None] = {}
    if results:
        from app.services.independent_job_runs import job_run_lineage

        chain = job_run_lineage(ctx, list({task for task, _ in results.values()}))
        jobs = await db.execute(
            select(IndependentChatJob, chain.c.run_id)
            .join(chain, chain.c.job_id == IndependentChatJob.id)
            .where(
                IndependentChatJob.parent_conversation_id == conversation.id,
                IndependentChatJob.parent_agent_id == conversation.agent_id,
                private_scope_predicate(IndependentChatJob, ctx),
            )
        )
        for item_job, run_id in jobs:
            key = (item_job.id, run_id, item_job.child_conversation_id)
            verified[key] = str(item_job.request_id) if item_job.child_run_id == run_id else None

    origins = {
        cid: await load_private_conversation(db, cid, ctx) for cid in {v[1] for v in refs.values()}
    }
    agents = {c.agent_id for c in [conversation, *origins.values()] if c and c.agent_id}
    names = dict(
        (
            await db.execute(
                select(Agent.id, Agent.name).where(
                    Agent.id.in_(agents), private_scope_predicate(Agent, ctx)
                )
            )
        )
        .tuples()
        .all()
    )
    for mid, (source, cid) in refs.items():
        origin = origins[cid]
        if not origin or not origin.agent_id or not conversation.agent_id:
            continue
        message_id = None
        if source == "subagent_result":
            key = (*results[mid], cid)
            if key not in verified:
                continue
            message_id = verified[key]
        output[mid] = Origin(
            message_id=message_id,
            source=source,
            sender=names.get(origin.agent_id),
            recipient=names.get(conversation.agent_id),
            title=origin.title,
            conversation_id=origin.id,
            agent_id=origin.agent_id,
        )
    return output
