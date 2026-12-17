"""Bind a registered background delegation to its parent without borrowing its run."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import Pins, check_access
from app.authz.execution_mode import enroll_new_chat
from app.authz.independent_job_history import readable_job_conversations
from app.authz.org_context import OrgContext
from app.authz.organization_execution_proof import live_proof
from app.authz.scoping import private_scope_predicate
from app.chat_recovery.fence import RunFence, current_run_fence
from app.config import settings
from app.models.agent import Agent
from app.models.conversation import INDEPENDENT_JOB_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.execution_contract import ExecutionRequest, Participant
from app.models.independent_chat_job import IndependentChatJob
from app.models.team import Task, Team
from app.services.execution_contract.admission import accept, bind_participant, request_for_run
from app.services.execution_contract.identity import Origin, Scope, digest, fingerprints
from app.team.access import Bound, deny, encode_pins, join, lock_team, owner, snapshot
from app.team.contract import new_reference
from app.team.settings import read_policy


async def register_job(
    db: AsyncSession,
    ctx: OrgContext,
    parent: ConversationRun,
    job: IndependentChatJob,
    child: ConversationRun,
    item: ConversationRunInput,
) -> None:
    fence = current_run_fence()
    if (
        not settings.team_messaging_enabled
        or not settings.team_messaging_budget
        or not settings.inbox_agent_sources_enabled
        or job.origin != "agent"
        or parent.execution_contract_version != 1
        or not fence
        or fence.contract_version != 1
        or fence.run_id != parent.id
        or fence.conversation_id != parent.conversation_id
        or fence.tenant != ctx
        or not (parent.recovery_runtime_digest or parent.runtime_materialization_sha256)
        or bool(parent.runtime_materialization_sha256) != bool(parent.runtime_materialized_at)
        or not await enroll_new_chat(db, ctx)
    ):
        return
    root = await read_policy(db, ctx, job.parent_agent_id)
    target = await read_policy(db, ctx, job.child_agent_id)
    if not (root.effective.team_parent and target.effective.team_parent):
        return
    proof = live_proof(db)
    request = await request_for_run(db, parent.id)
    if (
        not proof
        or not request
        or not proof.covers_conversation(parent.conversation_id)
        or not proof.covers_conversation(child.conversation_id)
        or request.conversation_id != parent.conversation_id
        or request.caller_user_id != ctx.user_id
        or request.state != "running"
        or parent.cancel_requested_at
        or parent.status != "running"
        or parent.agent_id != job.parent_agent_id
        or job.parent_run_id != parent.id
        or job.child_run_id != child.id
        or child.agent_id != job.child_agent_id
        or child.conversation_id != job.child_conversation_id
        or item.run_id != child.id
        or item.sender_task_id != job.id
        or item.sender_run_id != parent.id
        or item.sender_conversation_id != parent.conversation_id
        or not job.tool_call_id
    ):
        raise deny()
    result = await accept(
        db,
        Origin(
            Scope(ctx.tenant_id, ctx.org_id),
            "start",
            ctx.user_id,
            child.conversation_id,
            str(job.id),
            origin_request_id=request.request_id,
        ),
        proof,
        fingerprints([job.request_digest, job.tool_call_id, str(parent.id), str(item.id)]),
        config_digest=digest([job.capability_sha256, root.revision, target.revision]),
        input_id=item.id,
        deadline=request.deadline,
    )
    if not result.created:
        raise deny()
    person = await bind_participant(db, result.request_id, child)
    if person.actor_agent_id != job.child_agent_id:
        raise deny()
    item.execution_request_id = result.request_id
    await db.flush()
    parent_actor = await db.scalar(
        select(Participant).filter_by(
            request_id=request.request_id, run_id=parent.id, parent_path_id=None
        )
    )
    if not parent_actor:
        raise deny()
    parent_task = await join(
        db,
        fence,
        parent_actor.participant_id,
        delegation=None,
        pins=Pins(ctx, fence.pins_for(None)),
        budget=settings.team_messaging_budget,
    )

    await add_queued(db, ctx, job, person, parent_task.team_id)


def queued_digest(job: IndependentChatJob, actor: Participant) -> str:
    return digest(
        [str(job.id), str(job.child_run_id), str(actor.request_id), job.capability_sha256]
    )


async def add_queued(
    db: AsyncSession, ctx: OrgContext, job: IndependentChatJob, actor: Participant, team_id: UUID
) -> Task:
    policy = await read_policy(db, ctx, job.child_agent_id)
    label = (await db.get_one(Agent, job.child_agent_id)).name
    number = (await db.scalar(select(func.max(Task.number)).filter_by(team_id=team_id)) or 0) + 1
    prior = Task(
        id=new_reference(),
        **owner(ctx),
        team_id=team_id,
        participant_id=actor.participant_id,
        delegation_id=job.id,
        conversation_id=job.child_conversation_id,
        branch="default",
        checkpoint=str(job.child_run_id),
        mode="independent",
        number=number,
        label=label,
        runtime_digest=queued_digest(job, actor),
        credential_refs=encode_pins(Pins(ctx)),
        team_parent=policy.effective.team_parent,
        team_peer=policy.effective.team_peer,
        policy=str(policy.revision),
        state="queued",
        deadline=(await db.get_one(Team, team_id)).closes_at,
    )
    db.add(prior)
    await db.flush()
    return prior


async def registered(
    db: AsyncSession, ctx: OrgContext, run: ConversationRun, *, history: bool = False
) -> tuple[IndependentChatJob, Team, Participant]:
    root_run = await original(db, run)
    job = await db.scalar(
        select(IndependentChatJob)
        .where(
            private_scope_predicate(IndependentChatJob, ctx),
            IndependentChatJob.child_run_id == root_run.id,
            IndependentChatJob.child_agent_id == run.agent_id,
            IndependentChatJob.child_conversation_id == run.conversation_id,
            IndependentChatJob.origin == "agent",
        )
        .execution_options(populate_existing=True)
    )
    if not job or (job.cancel_requested_at and not history):
        raise deny()
    result = (
        await db.execute(
            select(Participant, ExecutionRequest, Team)
            .join(ExecutionRequest, ExecutionRequest.request_id == Participant.request_id)
            .join(Team, Team.request_id == ExecutionRequest.origin_request_id)
            .where(
                Participant.run_id == run.id,
                Participant.parent_path_id.is_(None),
                Participant.actor_agent_id == job.child_agent_id,
                Participant.caller_user_id == ctx.user_id,
                ExecutionRequest.source_kind == "start",
                ExecutionRequest.source_id == str(job.id),
                ExecutionRequest.root_run_id == root_run.id,
                ExecutionRequest.conversation_id == job.child_conversation_id,
                Team.tenant_id == ctx.tenant_id,
                Team.org_id == ctx.org_id,
                Team.user_id == ctx.user_id,
                Team.conversation_id == job.parent_conversation_id,
            )
        )
    ).one_or_none()
    if not result:
        raise deny()
    actor, request, team = result
    parent = await db.scalar(
        select(Participant).where(
            Participant.request_id == team.request_id,
            Participant.run_id == job.parent_run_id,
            Participant.parent_path_id.is_(None),
            Participant.actor_agent_id == job.parent_agent_id,
            Participant.caller_user_id == ctx.user_id,
        )
    )
    if not parent or (not history and team.closed):
        raise deny()
    parent_conv = await db.get_one(Conversation, team.conversation_id, populate_existing=True)
    child_conv = await db.get_one(Conversation, run.conversation_id, populate_existing=True)
    if (
        child_conv.source != INDEPENDENT_JOB_SOURCE
        or child_conv.active_branch_checkpoint_id
        or parent_conv.source != "ui"
        or (parent_conv.active_branch_checkpoint_id or "default") != team.branch
        or (await readable_job_conversations(db, ctx, job_ids=[job.id])).get(job.id)
        != child_conv.id
    ):
        raise deny()
    if not history:
        root = await read_policy(db, ctx, job.parent_agent_id)
        target = await read_policy(db, ctx, job.child_agent_id)
        if (
            not root.effective.team_parent
            or not target.effective.team_parent
            or (
                digest([job.capability_sha256, root.revision, target.revision])
                != request.config_digest
            )
        ):
            raise deny()
    return job, team, actor


async def join_job(db: AsyncSession, fence: RunFence, *, create: bool) -> tuple[Team, UUID]:
    ctx = fence.tenant
    run = await db.get_one(ConversationRun, fence.run_id)
    job, team, actor = await registered(db, ctx, run)
    pins = Pins(ctx, fence.pins_for(None))
    if (
        not settings.team_messaging_enabled
        or not settings.team_messaging_budget
        or not settings.inbox_agent_sources_enabled
        or run.execution_contract_version != 1
        or fence.contract_version != 1
        or fence.conversation_id != job.child_conversation_id
        or actor.resource_owner_user_id != ctx.user_id
    ):
        raise deny()
    prior = await db.scalar(select(Task).filter_by(team_id=team.id, delegation_id=job.id))
    if (not prior or prior.state == "queued") and create and run.source == "start":
        team = await lock_team(db, ctx, team.id, fence, joining=job.child_conversation_id)
        if not (await check_access(db, actor.participant_id, "child", pins)).allowed:
            raise deny()
        await registered(db, ctx, run)
        prior = await db.scalar(select(Task).filter_by(team_id=team.id, delegation_id=job.id))
        if not prior:
            prior = await add_queued(db, ctx, job, actor, team.id)
        if prior.state == "queued":
            if (
                prior.runtime_digest != queued_digest(job, actor)
                or prior.participant_id != actor.participant_id
            ):
                raise deny()
            prior.runtime_digest = snapshot(run, pins)
            prior.credential_refs = encode_pins(pins)
            prior.state = "running"
            await db.flush()
    if (
        not prior
        or prior.participant_id != actor.participant_id
        or prior.runtime_digest != snapshot(await original(db, run), pins)
        or prior.credential_refs != encode_pins(pins)
    ):
        raise deny()
    return team, prior.id


async def prepared_members(
    db: AsyncSession, ctx: OrgContext, run: ConversationRun
) -> dict[UUID, int]:
    from app.services.execution_contract.identity import ContractError

    if (
        not settings.team_messaging_enabled
        or not settings.team_messaging_budget
        or not settings.inbox_agent_sources_enabled
    ):
        return {}
    try:
        job, _, _ = await registered(db, ctx, run)
    except ContractError:
        return {}
    return {
        agent: (await read_policy(db, ctx, agent)).revision
        for agent in (job.parent_agent_id, job.child_agent_id)
    }


async def original(db: AsyncSession, run: ConversationRun) -> ConversationRun:
    if run.source == "start":
        return run
    from app.models.execution_contract import Continuation
    from app.team.parking import RESUME

    if run.source != "resume" or RESUME not in (run.metadata_json or {}):
        raise deny()
    root = await db.scalar(
        select(ConversationRun)
        .join(ExecutionRequest, ExecutionRequest.root_run_id == ConversationRun.id)
        .join(Continuation, Continuation.request_id == ExecutionRequest.request_id)
        .where(
            Continuation.target_run_id == run.parent_run_id,
            Continuation.wait_kind == "team_reply",
            Continuation.resumed_run_id == run.id,
            Continuation.consumed_at.is_not(None),
            ConversationRun.agent_id == run.agent_id,
            ConversationRun.conversation_id == run.conversation_id,
            ConversationRun.tenant_id == run.tenant_id,
            ConversationRun.org_id == run.org_id,
            ConversationRun.user_id == run.user_id,
            ConversationRun.source == "start",
        )
    )
    if not root:
        raise deny()
    return root


async def same_member(db: AsyncSession, member: Bound, run_id: UUID) -> bool:
    if member.run.id == run_id:
        return True
    if member.task.mode == "root":
        from app.team.activation import belongs

        return await belongs(db, member.task, run_id)
    if member.task.mode != "independent":
        return False
    prior = await db.get(ConversationRun, run_id)
    if not prior:
        return False
    return (await original(db, prior)).id == (await original(db, member.run)).id
