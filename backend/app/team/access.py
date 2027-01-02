import json
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid5

from pydantic import TypeAdapter
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.child_task_authorization import child_history_target, child_history_target_is_current
from app.authz.conversation_scope import load_private_conversation
from app.authz.execution_access import Pins, check_access, utc
from app.authz.execution_pins import CredentialPin
from app.authz.execution_transaction_tracker import claimed_locks
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.chat_recovery.fence import RunFence, lock_run_fence
from app.config import settings
from app.conversation_gate.ingress import Admitted, admit_input, inspect_text
from app.conversation_gate.policy import GatePolicy, GateScope, current_web_ingress_policy
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_child_task import ConversationChildTask
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import ExecutionRequest, Participant
from app.models.team import Task, Team, TeamSetting
from app.services.execution_contract.identity import ContractError, Scope, digest
from app.team.contract import Direction, Grants, allowed, new_reference
from app.team.settings import read_policy


def require_budget(team: Team) -> Decimal:
    cap = settings.team_messaging_budget
    if not cap or not team.budget or team.budget <= 0 or team.budget > cap:
        raise ContractError("budget_required")
    return team.budget


def owner(ctx: OrgContext) -> dict[str, UUID]:
    return {"tenant_id": ctx.tenant_id, "org_id": ctx.org_id, "user_id": ctx.user_id}


def deny(*, held: bool = False) -> ContractError:
    """``held``: whether it is allowed cannot be told now."""
    return ContractError("team_unavailable", retryable=held)


async def clock(db: AsyncSession) -> datetime:
    if db.get_bind().dialect.name == "postgresql":
        return utc((await db.execute(select(func.clock_timestamp()))).scalar_one())
    return datetime.now(UTC)


async def lock_team(
    db: AsyncSession,
    ctx: OrgContext,
    team_id: UUID,
    fence: RunFence | None = None,
    *,
    joining: UUID | None = None,
) -> Team:
    scope = select(Team).filter_by(**owner(ctx), id=team_id)
    existing = await db.scalar(scope)
    if not existing:
        raise deny()
    conv = await db.get_one(Conversation, existing.conversation_id)
    if not conv.agent_id:
        raise deny()
    participants = set(
        await db.scalars(
            select(Task.conversation_id).filter_by(
                **owner(ctx), team_id=team_id, mode="independent"
            )
        )
    )
    participants.add(conv.id)
    if joining and fence and joining == fence.conversation_id:
        participants.add(joining)
    await acquire_execution_proof(
        db, ctx, root_agent_id=conv.agent_id, conversation_ids=tuple(sorted(participants))
    )
    if fence is not None:
        if fence.tenant != ctx or fence.conversation_id not in participants:
            raise deny()
        with claimed_locks(db):
            await lock_run_fence(db, fence)
    row = await db.scalar(scope.with_for_update().execution_options(populate_existing=True))
    if not row:
        raise deny()
    return row


@dataclass(frozen=True, slots=True)
class Bound:
    task: Task
    participant: Participant
    run: ConversationRun
    pins: Pins
    policy: Grants


_CREDENTIALS = TypeAdapter(tuple[CredentialPin, ...])


def encode_pins(pins: Pins) -> str:
    return json.dumps(
        _CREDENTIALS.dump_python(pins.credentials, mode="json", exclude_none=True),
        sort_keys=True,
    )


async def stored_pins(db: AsyncSession, ctx: OrgContext, team: Team, task_id: UUID) -> Pins:
    raw = await db.scalar(
        select(Task.credential_refs).filter_by(**owner(ctx), team_id=team.id, id=task_id)
    )
    if not raw:
        raise deny()
    try:
        return Pins(ctx, _CREDENTIALS.validate_json(raw, strict=True))
    except ValueError as exc:
        raise deny() from exc


def snapshot(run: ConversationRun, pins: Pins) -> str:
    marker = run.recovery_runtime_digest or run.runtime_materialization_sha256
    if not marker or bool(run.runtime_materialization_sha256) != bool(run.runtime_materialized_at):
        raise deny()
    return digest([marker, str(pins.credentials), pins.files, pins.policy_epoch])


async def authorize_child(
    db: AsyncSession,
    ctx: OrgContext,
    run: ConversationRun,
    actor: Participant,
    *,
    again: bool = False,
) -> None:
    from app.exceptions import AppError
    from app.models.organization import Organization

    if not actor.actor_agent_id:
        raise deny()
    epoch = await db.scalar(select(Organization.authz_epoch).filter_by(id=ctx.org_id))
    if epoch is None:
        raise deny()
    try:
        target = await child_history_target(
            db,
            ctx,
            run.id,
            actor.actor_agent_id,
            conversation_id=run.conversation_id,
            epoch=epoch,
            propagate_outage=again,
        )
    except AppError as exc:
        if not again:
            raise
        raise deny(held=True) from exc
    if not target or not await child_history_target_is_current(
        db, ctx, target, (run.id,), stopped=again
    ):
        raise deny()


async def _child(
    db: AsyncSession, actor: Participant, invocation: UUID, *, accepted: bool = False
) -> ConversationChildTask:
    rows = await db.scalars(
        select(ConversationChildTask)
        .filter_by(current_run_id=actor.run_id, child_agent_id=actor.actor_agent_id)
        .execution_options(populate_existing=True)
    )
    for row in rows:
        if (
            row.status in ("running", "awaiting_approval")
            or (accepted and row.status == "completed")
        ) and uuid5(uuid5(row.child_agent_id, row.checkpoint_ns), row.tool_call_id) == invocation:
            return row
    raise deny()


async def join(
    db: AsyncSession,
    fence: RunFence,
    participant_id: UUID,
    *,
    delegation: UUID | None,
    pins: Pins,
    budget: Decimal | None = None,
) -> Task:
    """Once the chat read something of other chats or was given a file, a helper only gets its
    task, as where team messages are off. One of a split was checked when the split began."""
    ctx = fence.tenant
    Scope(ctx.tenant_id, ctx.org_id).require_active()
    if (
        pins.context != ctx
        or not settings.team_messaging_enabled
        or not settings.inbox_agent_sources_enabled
        or not (await check_access(db, participant_id, "child", pins, ask_lenders=False)).allowed
    ):
        raise deny()
    with claimed_locks(db):
        run = await lock_run_fence(db, fence)
    actor = await db.get_one(Participant, participant_id)
    req = await db.get_one(ExecutionRequest, actor.request_id, with_for_update=True)
    conv = await load_private_conversation(db, run.conversation_id, ctx)
    if (
        not conv
        or conv.source != "ui"
        or req.source_kind not in ("chat", "start")
        or run.run_source != "CHAT"
        or not actor.actor_agent_id
        or run.execution_contract_version != 1
        or actor.run_id != run.id
        or run.cancel_requested_at
        or actor.resource_owner_user_id != ctx.user_id
        or bool(actor.parent_path_id) != bool(delegation)
        or not set(fence.pins_for(actor.actor_agent_id if delegation else None)).issubset(
            pins.credentials
        )
    ):
        raise deny()
    agent = await db.get_one(Agent, actor.actor_agent_id)
    policy = await read_policy(db, ctx, agent.id)
    grants = policy.effective
    if not grants.team_parent and not grants.team_peer:
        raise deny()
    signature = snapshot(run, pins)
    branch = conv.active_branch_checkpoint_id or "default"
    team = await db.scalar(
        select(Team).filter_by(**owner(ctx), request_id=req.request_id).with_for_update()
    )
    from app.team.resume import follows

    if not team:
        if delegation or (
            req.root_run_id != run.id
            and not await follows(db, ctx, req, run, actor, req.root_run_id)
        ):
            raise deny()
        team = Team(
            **owner(ctx),
            request_id=req.request_id,
            conversation_id=conv.id,
            branch=branch,
            budget=budget,
            closes_at=req.deadline,
        )
        db.add(team)
        await db.flush()
    if team.closed or team.branch != branch or team.conversation_id != conv.id:
        raise deny()
    identity = delegation or req.request_id
    prior = await db.scalar(select(Task).filter_by(team_id=team.id, delegation_id=identity))
    if prior:
        if prior.participant_id != participant_id:
            if prior.mode != ("delegated" if delegation else "root") or prior.state != "running":
                raise deny()
            previous = await resolve(db, team, prior.id, pins, "publish")
            if previous.participant.path_id != actor.path_id or not await follows(
                db, ctx, req, run, actor, previous.run.id
            ):
                raise deny()
            if delegation:
                await authorize_child(db, ctx, run, actor)
                await _child(db, actor, delegation)
            prior.participant_id = participant_id
            prior.runtime_digest = signature
            await db.flush()
        if prior.runtime_digest != signature:
            raise deny()
        return prior
    number = 0
    if delegation:
        from app.feature_settings import child_instructions_allowed
        from app.team.sources import authorized
        from app.team.split import child_scope

        if not await child_instructions_allowed(db, ctx):
            raise deny()
        if not child_scope.get() and not await authorized(
            db, ctx, conv.id, private=False, inputs=True
        ):
            raise deny()
        await authorize_child(db, ctx, run, actor)
        await _child(db, actor, delegation)
        root = await db.scalar(
            select(Participant)
            .join(Task, Task.participant_id == Participant.participant_id)
            .where(Task.team_id == team.id, Task.number == 0)
        )
        if not root or actor.parent_path_id != root.path_id:
            raise deny()
        number = (
            await db.scalar(select(func.max(Task.number)).filter_by(team_id=team.id)) or 0
        ) + 1
    task = Task(
        id=new_reference(),
        **owner(ctx),
        team_id=team.id,
        participant_id=participant_id,
        delegation_id=identity,
        conversation_id=conv.id,
        branch=branch,
        checkpoint=conv.active_branch_checkpoint_id or str(run.id),
        mode="delegated" if delegation else "root",
        number=number,
        label=agent.name,
        runtime_digest=signature,
        credential_refs=encode_pins(pins),
        team_parent=grants.team_parent,
        team_peer=grants.team_peer,
        policy=str(policy.revision),
        state="running",
        deadline=team.closes_at,
    )
    db.add(task)
    await db.flush()
    return task


async def resolve(
    db: AsyncSession,
    team: Team,
    task_id: UUID,
    pins: Pins,
    action: str,
    *,
    accepted: bool = False,
    posted_reply: bool = False,
    owner_decision: bool = False,
    without: Collection[UUID] = (),
    again: bool = False,
) -> Bound:
    """``publish`` proves what was already read, so the chat may have gone on in another branch.

    ``without``: what the reader leaves out (``withdrawn``). ``again``: whether the member's keys,
    tools and skills may have changed since (``check_access``)."""
    ctx = pins.context
    Scope(ctx.tenant_id, ctx.org_id).require_active()
    task = await db.scalar(
        select(Task)
        .filter_by(**owner(ctx), team_id=team.id, id=task_id)
        .execution_options(populate_existing=True)
    )
    if not task or not settings.inbox_agent_sources_enabled:
        raise deny()
    passive = (
        task.mode == "root"
        and task.state == "idle"
        and (action == "read" or posted_reply or owner_decision)
    ) or (posted_reply and task.mode == "independent" and task.state == "completed")
    actor = await db.get_one(Participant, task.participant_id, populate_existing=True)
    if (
        not actor.run_id
        or not actor.actor_agent_id
        or (task.mode != "independent" and actor.request_id != team.request_id)
    ):
        raise deny()
    access = await check_access(
        db,
        actor.participant_id,
        "publish" if passive else action,
        pins,
        again=again,
        ask_lenders=False,
    )
    if not access.allowed:
        raise deny(held=access.code == "held")
    run = await db.get_one(ConversationRun, actor.run_id, populate_existing=True)
    conv = await db.get_one(Conversation, task.conversation_id, populate_existing=True)
    if (
        run.conversation_id != conv.id
        or (task.mode != "independent" and conv.source != "ui")
        or run.execution_contract_version != 1
        or (action != "publish" and (conv.active_branch_checkpoint_id or "default") != task.branch)
        or (task.mode != "independent" and task.branch != team.branch)
        or (task.mode != "independent" and snapshot(run, pins) != task.runtime_digest)
    ):
        raise deny()
    from app.team.sources import authorized

    if not await authorized(
        db, ctx, task.conversation_id, private=True, inputs=True, without=without
    ):
        raise deny()
    if task.mode == "delegated":
        await authorize_child(db, ctx, run, actor, again=again)
    elif task.mode == "independent":
        from app.team.independent import original, queued_digest, registered

        job, group, participant = await registered(db, ctx, run, history=action == "publish")
        if (
            group.id != team.id
            or job.id != task.delegation_id
            or participant.participant_id != task.participant_id
        ):
            raise deny()
        if task.state == "queued":
            if (
                action not in ("publish", "read")
                or run.status != "queued"
                or run.cancel_requested_at
                or task.runtime_digest != queued_digest(job, actor)
                or pins.credentials
            ):
                raise deny()
            from app.authz.independent_job_authority import require_job_authority
            from app.exceptions import AppError

            try:
                await require_job_authority(db, job, ctx)
            except AppError as exc:
                raise deny() from exc
        elif snapshot(await original(db, run), pins) != task.runtime_digest:
            raise deny()
    elif task.mode == "dynamic":
        from app.models.team import Split

        delegation = await db.scalar(
            select(Split).filter_by(
                **owner(ctx),
                team_id=team.id,
                id=task.delegation_id,
                run_id=run.id,
                child_agent_id=None,
            )
        )
        if (
            not delegation
            or actor.parent_path_id
            or delegation.delegation_id != task.delegation_id
            or task.id != delegation.id
            or (action != "publish" and not accepted and delegation.state in ("done", "returned"))
            or delegation.state in ("failed", "review")
            or (delegation.state == "cancelled" and action != "publish")
        ):
            raise deny()
        if action != "publish" and not settings.team_split_enabled:
            raise deny()
    elif task.mode != "root":
        raise deny()
    if action != "publish":
        completed = passive and run.status == "completed"
        if (
            not settings.team_messaging_enabled
            or team.closed
            or (
                not completed
                and task.state not in {"running", "queued", "children", "idle", "waiting"}
            )
            or run.cancel_requested_at
            or (not completed and run.status not in {"running", "interrupted", "queued"})
            or min(utc(team.closes_at), utc(task.deadline)) <= await clock(db)
        ):
            raise deny()
        if task.mode == "delegated":
            from app.feature_settings import child_instructions_allowed

            if not await child_instructions_allowed(db, ctx):
                raise deny()
            await _child(db, actor, task.delegation_id, accepted=accepted)
    current = await read_policy(db, ctx, actor.actor_agent_id, history=action == "publish")
    if current.revision < int(task.policy):
        raise deny()
    since = (
        await db.scalars(
            select(TeamSetting)
            .filter_by(**owner(ctx), agent_id=actor.actor_agent_id)
            .where(TeamSetting.revision > int(task.policy))
        )
    ).all()
    retained = Grants(
        current.effective.team_parent and all(v.team_parent is not False for v in since),
        current.effective.team_peer and all(v.team_peer is not False for v in since),
    )
    return Bound(task, actor, run, pins, retained)


def pair(source: Bound, target: Bound, *, answer: bool = False) -> None:
    a, b = source.task, target.task
    if a.id == b.id or a.team_id != b.team_id or (a.number == 0 and not answer):
        raise deny()
    from app.conversation_reference.lineage import KEY

    if a.mode == "root" and KEY in (source.run.metadata_json or {}):
        raise deny()
    direction = Direction.peer if a.number and b.number else Direction.parent
    if not allowed(
        direction,
        Grants(a.team_parent, a.team_peer),
        source.policy,
        Grants(b.team_parent, b.team_peer),
        target.policy,
    ):
        raise deny()


async def screen(
    db: AsyncSession, source: Bound, target: Bound, body: str, rules: GatePolicy | None = None
) -> tuple[str, str, str]:
    """``rules``: what the team's company checks now, when the caller has read it."""
    text, outgoing, incoming, _ = await screen_message(db, source, target, body, rules)
    return text, outgoing, incoming


async def screen_message(
    db: AsyncSession, source: Bound, target: Bound, body: str, rules: GatePolicy | None = None
) -> tuple[str, str, str, Admitted]:
    outgoing = rules or await current_web_ingress_policy(db, source.task.tenant_id)
    safe = await inspect_text(outgoing, body, direction="egress")
    incoming = rules or await current_web_ingress_policy(db, target.task.tenant_id)
    checked, proof = await admit_input(
        incoming,
        GateScope.from_context(
            target.pins.context, target.run.conversation_id, "input", "team", sender="agent"
        ),
        {"text": safe},
    )
    return checked["text"], outgoing.version, incoming.version, proof
