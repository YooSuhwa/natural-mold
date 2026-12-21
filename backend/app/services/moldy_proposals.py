"""Bind a non-executing model suggestion to one private chat input and its current authority."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.moldy_platform import NAME
from app.agent_runtime.moldy_proposals import ProposalRequest
from app.approvals.emergency import refuse_run
from app.authz.conversation_agent_checks import current_authz, require_agent_run
from app.authz.moldy_tasks import eligible
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import current_web_ingress_policy, read_private_text_policy
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.moldy import MoldyProfile, MoldyRequest
from app.schemas.moldy import MainContext, WorkProposal
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.chat.run_agents import get_run_agent_with_tools
from app.services.independent_jobs import owned_run
from app.services.moldy_candidates import exact_targets
from app.services.moldy_context import resolve_main_target, stale_context
from app.services.moldy_delegations import researcher
from app.services.moldy_models import check_model
from app.services.moldy_selections import selected
from app.services.moldy_sessions import owner
from app.services.moldy_tasks import instruction, latest_instruction
from app.services.tenant_usage import my_usage_limit
from app.services.tenants.versioning import etag


def records(ctx: OrgContext):
    return select(MoldyRequest).where(
        private_scope_predicate(MoldyRequest, ctx), MoldyRequest.operation.startswith("suggest.")
    )


async def evaluate(db, ctx, run, main, choice: ProposalRequest):
    meta = run.metadata_json or {}
    if (
        run.source != "chat"
        or run.run_source != "CHAT"
        or not run.agent_id
        or meta.get("moldy_proposals_v1") is not True
        or meta.get("inbox_source")
        or meta.get(NAME) != main.model_dump(mode="json")
        or main.checkpoint_id
    ):
        raise stale_context()
    target = await resolve_main_target(db, ctx, run.conversation_id, main)
    if not target:
        raise stale_context()
    await check_model(db, ctx, target.profile_id)
    await require_agent_run(ctx, run.agent_id)
    await refuse_run(db, tenant_id=ctx.tenant_id, agent_id=run.agent_id)
    root = await get_run_agent_with_tools(db, run.agent_id, ctx)
    if not root or not root.is_moldy_managed or root.archived_at or root.status != "active":
        raise stale_context()
    source = await instruction(db, ctx, run)
    policy = await current_web_ingress_policy(db, ctx.tenant_id)
    private = await read_private_text_policy(db, ctx.tenant_id)
    if source.policy != policy.version or private.version != meta.get("moldy_context_policy"):
        raise stale_context()
    safe = await inspect_text(policy, source.text)
    if await inspect_text(private, safe) != safe:
        raise stale_context()
    if choice.kind != "monitor" and (await my_usage_limit(db, ctx)).is_blocked:
        raise stale_context()
    picks = await selected(db, ctx, run.conversation_id, source.source)
    agent = None
    if choice.kind == "delegate":
        if picks:
            if len(picks) != 1 or picks[0]["kind"] != "agent":
                raise stale_context()
            key = UUID(picks[0]["id"])
            if choice.researcher and picks[0]["label"] != choice.researcher:
                raise stale_context()
        else:
            if not choice.researcher or choice.researcher not in safe:
                raise stale_context()
            candidates = await exact_targets(db, ctx, current_authz(), {"agent"})
            ids = [c.id for c in candidates.values() if c.label == choice.researcher]
            if len(ids) != 1:
                raise stale_context()
            key = ids[0]
        agent = await researcher(db, ctx, key, current_authz())
        if await inspect_text(private, agent.name, direction="egress") != agent.name:
            raise stale_context()
    elif picks or choice.kind == "self" and not await eligible(db, ctx, root):
        raise stale_context()
    elif choice.kind == "briefing":
        from app.services.moldy_briefings import require_calendar_policy

        profile = await db.get_one(MoldyProfile, target.profile_id)
        await require_calendar_policy(db, ctx, profile)
    stamp = ag_ui_request_digest(
        [
            main.model_dump(mode="json"),
            str(run.conversation_id),
            str(run.id),
            str(root.id),
            str(root.model_id),
            str(source.source),
            source.revision,
            policy.version,
            private.version,
            safe,
            choice.kind,
            choice.recurrence,
            choice.local_time,
            [str(agent.id), etag(agent.updated_at)] if agent else None,
        ]
    )
    return source.source, agent, stamp


async def propose(
    db: AsyncSession,
    ctx: OrgContext,
    run: ConversationRun,
    main: MainContext,
    choice: ProposalRequest,
) -> dict:
    if run.status != "running":
        raise stale_context()
    source, agent, stamp = await evaluate(db, ctx, run, main, choice)
    previous = await db.scalar(records(ctx).where(MoldyRequest.request_id == run.id))
    if previous and previous.request_hash != stamp:
        raise stale_context()
    if not previous:
        from app.services.moldy_access_run import require_main_action

        await require_main_action(db, ctx, "work", run=run)
        op = "suggest." + choice.kind
        if choice.kind == "briefing":
            op += f".{choice.recurrence}.{choice.local_time}"
        db.add(
            MoldyRequest(
                **owner(ctx),
                operation=op,
                request_id=run.id,
                target_id=source,
                execution_request_id=agent.id if agent else None,
                main_generation=main.main_generation,
                request_hash=stamp,
            )
        )
        await db.flush()
    return {
        "status": "unsupported" if choice.kind == "monitor" else "confirmation_required",
        "started": False,
    }


async def projection(db, ctx, cid, main, row):
    run = await owned_run(db, cid, row.request_id, ctx)
    if run.status != "completed" or row.main_generation != main.main_generation:
        raise stale_context()
    _, kind, *plan = row.operation.split(".")
    name = None
    if row.execution_request_id:
        agent = await researcher(db, ctx, row.execution_request_id, current_authz())
        name = agent.name
    choice = ProposalRequest(
        kind=kind,
        researcher=name,
        recurrence=plan[0] if plan else None,
        local_time=plan[1] if plan else None,
    )
    source, agent, stamp = await evaluate(db, ctx, run, main, choice)
    if (
        source != row.target_id
        or stamp != row.request_hash
        or (agent.id if agent else None) != row.execution_request_id
    ):
        raise stale_context()
    return WorkProposal(
        kind=choice.kind,
        source=run.id,
        request_id=row.id,
        name=name,
        target_id=row.execution_request_id,
        recurrence=choice.recurrence,
        local_time=choice.local_time,
    )


async def current(db, ctx, cid, main, latest) -> WorkProposal | None:
    row = await db.scalar(records(ctx).where(MoldyRequest.request_id == latest))
    if not row:
        return None
    used = await db.scalar(
        select(MoldyRequest.id)
        .where(
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.request_id == row.id,
            MoldyRequest.operation.in_(
                (
                    "task.start",
                    "research.reject",
                    "research.link",
                    "briefing.confirm",
                    "briefing.reject",
                )
            ),
        )
        .limit(1)
    )
    if used:
        return None
    try:
        return await projection(db, ctx, cid, main, row)
    except (AppError, HTTPException):
        return None


async def verify_action(db, ctx, cid, main, key, kind, *, source=None, target=None, plan=None):
    row = await db.scalar(records(ctx).where(MoldyRequest.id == key))
    if not row:
        return None
    if row.request_id != await latest_instruction(db, ctx, cid):
        raise stale_context()
    item = await projection(db, ctx, cid, main, row)
    if (
        kind != item.kind
        or target != item.target_id
        or (source and source != item.source)
        or (plan and (plan.local_time != item.local_time or plan.recurrence != item.recurrence))
    ):
        raise stale_context()
    return item.source
