from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.emergency import refuse_run
from app.async_tasks.targets import prepared_target_ids
from app.authz.agent_delegations import commit_and_apply
from app.authz.conversation_agent_checks import require_agent_run
from app.authz.independent_job_authority import (
    authorize_independent_target,
    supports_independent_chat_memory,
)
from app.authz.org_context import OrgContext
from app.authz.runtime import runtime_authz
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import current_web_ingress_policy
from app.error_codes import conversation_not_found
from app.exceptions import ConflictError
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.moldy import MoldyConfirmation, MoldyRequest, MoldyStep, MoldyWork
from app.schemas.agent import AgentUpdate
from app.schemas.moldy import DelegationRequest, DelegationView, MainContext, WorkRequest
from app.services.ag_ui_request_digest import ag_ui_request_digest as digest
from app.services.agent_query_service import get_agent
from app.services.agent_update_service import update_agent
from app.services.independent_jobs import independent_jobs_available, jobs_allowed, owned_run
from app.services.moldy_context import resolve_main_target
from app.services.moldy_sessions import owner
from app.services.moldy_tasks import Instruction, instruction, latest_instruction
from app.services.moldy_work_target import changed
from app.services.tenants.versioning import etag


def unavailable() -> ConflictError:
    return ConflictError(
        "MOLDY_DELEGATION_UNAVAILABLE",
        "이 에이전트에 조사를 맡길 수 없어요. 실행 권한과 모델, 연결된 도구를 확인해 주세요.",
    )


async def researcher(
    db: AsyncSession, ctx: OrgContext, target: UUID, authz: AuthzService, *, explain: bool = False
) -> Agent:
    from app.authz.moldy_links import research_skills
    from app.services.readiness_service import assess_agent

    if not independent_jobs_available() or not await jobs_allowed(db, ctx, user_started=True):
        raise unavailable()
    await require_agent_run(ctx, target, authz=authz)
    await refuse_run(db, tenant_id=ctx.tenant_id, agent_id=target)
    child = await get_agent(db, target, ctx)
    if not child or child.is_moldy_managed or child.archived_at or child.status != "active":
        raise conversation_not_found()
    if (
        child.tool_links
        or child.mcp_tool_links
        or child.sub_agent_links
        or not await research_skills(db, ctx, child.id)
        or child.workflow_links
    ):
        raise unavailable()
    own_settings = explain and (child.tenant_id, child.org_id, child.user_id) == (
        ctx.tenant_id,
        ctx.org_id,
        ctx.user_id,
    )
    if not await prepared_target_ids(db, ctx, [target]):
        if own_settings and child.runtime_policy is None:
            raise ConflictError(
                "MOLDY_RESEARCH_RUNTIME",
                "담당자의 실행 동작을 직접 설정한 뒤 다시 확인해 주세요.",
            )
        raise unavailable()
    if not await supports_independent_chat_memory(db, ctx, target):
        if own_settings:
            raise ConflictError(
                "MOLDY_RESEARCH_MEMORY",
                "독립 조사를 맡기려면 담당자의 기억 저장 설정을 확인해 주세요.",
            )
        raise unavailable()
    readiness = await assess_agent(db, authz, ctx, target, with_visibility=False)
    if readiness.overall != "ready":
        raise unavailable()
    return child


def proposal(
    main: MainContext,
    execution: UUID,
    run: UUID,
    source: Instruction,
    root: Agent,
    target: Agent,
    action: str,
    instruction_text: str | None,
) -> str:
    return digest(
        [
            main.model_dump(mode="json"),
            str(execution),
            str(run),
            str(source.source),
            source.revision,
            source.policy,
            str(root.id),
            etag(root.updated_at),
            str(target.id),
            etag(target.updated_at),
            action,
            instruction_text,
        ]
    )


async def link_version(db: AsyncSession, root: Agent, child: Agent, source: Instruction) -> str:
    row = (
        await db.execute(
            select(
                AgentSubAgentLink.created_at,
                AgentSubAgentLink.delegated_by,
                AgentSubAgentLink.required,
            )
            .where(
                AgentSubAgentLink.parent_agent_id == root.id,
                AgentSubAgentLink.sub_agent_id == child.id,
                AgentSubAgentLink.link_status == "active",
            )
            .with_for_update(read=True)
        )
    ).one_or_none()
    if not row:
        raise changed()
    return digest(
        [
            row.created_at.isoformat(),
            str(row.delegated_by),
            row.required,
            etag(child.updated_at),
            source.policy,
            source.revision,
        ]
    )


async def review(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService, data: DelegationRequest
) -> DelegationView:
    cid = data.conversation_id
    await resolve_main_target(db, ctx, cid, data.main)
    run = await owned_run(db, cid, data.instruction_ref, ctx)
    if not run.agent_id or run.agent_id == data.target_id:
        raise conversation_not_found()
    await require_agent_run(ctx, run.agent_id, authz=authz)
    await refuse_run(db, tenant_id=ctx.tenant_id, agent_id=run.agent_id)
    root = await get_agent(db, run.agent_id, ctx)
    if (
        not root
        or not root.is_moldy_managed
        or run.status != "completed"
        or run.source != "chat"
        or run.run_source != "CHAT"
    ):
        raise conversation_not_found()
    if await latest_instruction(db, ctx, cid) != run.id:
        raise changed()
    source = await instruction(db, ctx, run)
    child = await researcher(db, ctx, data.target_id, authz, explain=data.operation == "review")
    ids = [link.sub_agent_id for link in root.sub_agent_links]
    linked = child.id in ids
    action = "delegate" if linked else "link"
    key = digest(data.model_dump(mode="json"))
    op = "research." + data.operation
    prior = await db.scalar(
        select(MoldyRequest).where(
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.operation == op,
            MoldyRequest.request_id == data.request_id,
        )
    )
    if prior and prior.request_hash != key:
        raise changed()
    if not prior and data.operation != "reject":
        from app.services.moldy_access_run import require_main_action
        from app.services.moldy_proposals import verify_action

        await require_main_action(db, ctx, "delegate", run=run, lock=False)
        await verify_action(
            db,
            ctx,
            cid,
            data.main,
            data.request_id,
            "delegate",
            source=run.id,
            target=data.target_id,
        )
    card_id = prior.target_id if prior else data.confirmation_id
    preview = None
    if linked and not (prior and data.operation == "link"):
        policy = await current_web_ingress_policy(db, ctx.tenant_id)
        if policy.version != source.policy:
            raise changed()
        preview = await inspect_text(policy, source.text)
    stamp = proposal(data.main, cid, run.id, source, root, child, action, preview)
    now = datetime.now(UTC)
    if card_id:
        card = await db.scalar(
            select(MoldyConfirmation).where(
                private_scope_predicate(MoldyConfirmation, ctx),
                MoldyConfirmation.id == card_id,
                MoldyConfirmation.target_id == child.id,
            )
        )
        if not card:
            raise conversation_not_found()
        if prior and data.operation != "review":
            if card.decision != data.operation:
                raise changed()
            if data.operation == "link":
                version = await link_version(db, root, child, source)
                approved = await db.scalar(
                    select(MoldyStep.target_version).where(
                        private_scope_predicate(MoldyStep, ctx),
                        MoldyStep.id == card.step_id,
                        MoldyStep.original_run_id == run.id,
                        MoldyStep.step_key == "link",
                        MoldyStep.state == "completed",
                    )
                )
                if approved != version:
                    raise changed()
            return DelegationView(
                confirmation_id=card.id,
                target_id=child.id,
                name=child.name,
                action="next_turn" if data.operation == "link" else "rejected",
            )
        if card.change_hash != stamp or card.decision or card.expires_at.replace(tzinfo=UTC) <= now:
            raise changed()
    else:
        if linked:
            await authorize_independent_target(db, run, ctx, child.id)
            await resolve_main_target(db, ctx, cid, data.main, lock=True)
        work = MoldyWork(
            **owner(ctx),
            conversation_id=data.main.main_conversation_id,
            main_generation=data.main.main_generation,
            execution_mode="delegation",
            operation="research.review",
            state="waiting",
        )
        db.add(work)
        await db.flush()
        step = MoldyStep(
            **owner(ctx),
            work_id=work.id,
            step_key=action,
            state="waiting",
            original_run_id=run.id,
            source_ref=source.source,
            args_ref=child.id,
            args_hash=stamp,
            policy_ref=source.policy,
        )
        db.add(step)
        await db.flush()
        card = MoldyConfirmation(
            **owner(ctx),
            step_id=step.id,
            revision=1,
            target_id=child.id,
            change_hash=stamp,
            expires_at=now + timedelta(minutes=10),
        )
        db.add(card)
        await db.flush()
    if not prior:
        if data.operation != "reject":
            await require_main_action(db, ctx, "delegate", run=run)
        if data.operation == "link":
            if linked:
                raise changed()
            await update_agent(
                db,
                root,
                AgentUpdate(sub_agent_ids=[*ids, child.id], confirm_delegation=True),
                context=ctx,
                expected_version=etag(root.updated_at),
            )
            await resolve_main_target(db, ctx, cid, data.main)
            action = "next_turn"
        if data.operation != "review":
            step = await decide(db, ctx, card.id, stamp, data.operation)
            if data.operation == "link":
                step.target_version = await link_version(db, root, child, source)
            if data.operation == "reject":
                action = "rejected"
        db.add(
            MoldyRequest(
                **owner(ctx),
                operation=op,
                request_id=data.request_id,
                request_hash=key,
                target_id=card.id,
                main_generation=data.main.main_generation,
            )
        )
        await commit_and_apply(db, authz)
    return DelegationView(
        confirmation_id=card.id,
        target_id=child.id,
        name=child.name,
        action=action,
        instruction=preview if action == "delegate" else None,
    )


async def decide(
    db: AsyncSession, ctx: OrgContext, card_id: UUID, stamp: str, decision: str
) -> MoldyStep:
    row = (
        await db.execute(
            select(MoldyConfirmation, MoldyStep, MoldyWork)
            .join_from(MoldyConfirmation, MoldyStep, MoldyStep.id == MoldyConfirmation.step_id)
            .join(MoldyWork, MoldyWork.id == MoldyStep.work_id)
            .where(
                private_scope_predicate(MoldyConfirmation, ctx),
                private_scope_predicate(MoldyStep, ctx),
                private_scope_predicate(MoldyWork, ctx),
                MoldyConfirmation.id == card_id,
                MoldyWork.operation == "research.review",
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if not row:
        raise conversation_not_found()
    card, step, work = row
    now = datetime.now(UTC)
    if (
        card.change_hash != stamp
        or card.decision
        or card.expires_at.replace(tzinfo=UTC) <= now
        or (decision != "reject" and decision != step.step_key)
    ):
        raise changed()
    card.decision = decision
    card.decided_at = now
    work.state = step.state = "cancelled" if decision == "reject" else "completed"
    await db.flush()
    return step


async def confirm_research(
    db: AsyncSession,
    ctx: OrgContext,
    data: WorkRequest,
    source: Instruction,
    root_id: UUID,
    safe: str,
) -> None:
    ref = data.typed_args.delegation
    if not ref:
        raise changed()
    child = await researcher(db, ctx, ref.target_id, runtime_authz())
    root = await get_agent(db, root_id, ctx)
    if not root or not root.is_moldy_managed:
        raise conversation_not_found()
    stamp = proposal(
        data.main,
        data.conversation_id,
        data.typed_args.instruction_ref,
        source,
        root,
        child,
        "delegate",
        safe,
    )
    await decide(db, ctx, ref.confirmation_id, stamp, "delegate")
