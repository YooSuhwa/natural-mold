from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import registration
from app.authz.builder_scope import private_builder_session
from app.authz.conversation_agent_checks import require_agent_run
from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import current_web_ingress_policy
from app.error_codes import conversation_not_found
from app.exceptions import AppError
from app.models.builder_session import BuilderSession
from app.models.moldy import MoldyProfile, MoldyRequest, MoldyStep, MoldyWork
from app.schemas.builder import BuilderStatus
from app.schemas.moldy import BuildRequest, BuildView
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.builder_session_service import create_session
from app.services.independent_jobs import owned_run
from app.services.moldy_context import resolve_main_target
from app.services.moldy_sessions import owner
from app.services.moldy_tasks import instruction, latest_instruction
from app.services.moldy_work_target import changed


async def permitted(db: AsyncSession, ctx: OrgContext, authz: AuthzService) -> None:
    await authz.require_cap(ctx, "cap_create_agent", legacy=True)
    await registration.admit(db, ctx, "agent")


def projection(ctx: OrgContext, cid: UUID, generation: int):
    return (
        select(MoldyWork.id, MoldyStep.original_run_id, BuilderSession)
        .join_from(MoldyWork, MoldyStep, MoldyStep.work_id == MoldyWork.id)
        .join(BuilderSession, BuilderSession.id == MoldyStep.source_ref)
        .where(
            private_scope_predicate(MoldyWork, ctx),
            private_scope_predicate(MoldyStep, ctx),
            private_builder_session(ctx),
            MoldyWork.operation == "agent.draft",
            MoldyWork.conversation_id == cid,
            MoldyWork.main_generation == generation,
            MoldyStep.step_key == "draft",
        )
        .order_by(MoldyWork.created_at.desc(), MoldyWork.id.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )


def view(wid: UUID, session: BuilderSession) -> BuildView:
    return BuildView(
        work_id=wid,
        session_id=session.id,
        agent_id=session.agent_id,
        status=BuilderStatus(session.status),
    )


async def builder_home(
    db: AsyncSession,
    ctx: OrgContext,
    authz: AuthzService,
    profile: MoldyProfile,
    latest: UUID | None,
) -> tuple[UUID | None, BuildView | None]:
    if not profile.main_conversation_id:
        return None, None
    try:
        await permitted(db, ctx, authz)
    except AppError as exc:
        if exc.status in {403, 404}:
            return None, None
        raise
    row = (
        await db.execute(projection(ctx, profile.main_conversation_id, profile.main_generation))
    ).first()
    if row is None:
        return latest, None
    wid, run_id, session = row
    if session.status not in {BuilderStatus.COMPLETED, BuilderStatus.FAILED} or run_id == latest:
        latest = None
    return latest, view(wid, session)


async def draft(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService, data: BuildRequest
) -> BuildView:
    cid = data.conversation_id
    await resolve_main_target(db, ctx, cid, data.main)
    await permitted(db, ctx, authz)
    parent = await require_private_conversation(db, cid, ctx)
    run = await owned_run(db, cid, data.typed_args.instruction_ref, ctx)
    if (
        not run.agent_id
        or parent.agent_id != run.agent_id
        or parent.source != "ui"
        or parent.side_chat_parent_id
        or run.source != "chat"
        or run.run_source != "CHAT"
    ):
        raise conversation_not_found()
    if run.status != "completed":
        raise changed()
    before = await instruction(db, ctx, run)
    policy = await current_web_ingress_policy(db, ctx.tenant_id)
    if before.policy != policy.version or len(before.text) > 2000:
        raise changed()
    safe = await inspect_text(policy, before.text)
    if not safe.strip() or len(safe) > 2000:
        raise changed()
    await acquire_execution_proof(db, ctx, root_agent_id=run.agent_id, conversation_ids=(cid,))
    await resolve_main_target(db, ctx, cid, data.main, lock=True)
    await require_agent_run(ctx, run.agent_id, authz=authz)
    await permitted(db, ctx, authz)
    run = await owned_run(db, cid, run.id, ctx, lock=True)
    if run.status != "completed" or before != await instruction(db, ctx, run):
        raise changed()
    digest = ag_ui_request_digest(data.model_dump(mode="json"))
    prior = await db.scalar(
        select(MoldyRequest).where(
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.operation == data.operation,
            MoldyRequest.request_id == data.request_id,
        )
    )
    query = projection(ctx, data.main.main_conversation_id, data.main.main_generation)
    if prior:
        row = (await db.execute(query.where(MoldyWork.id == prior.target_id))).first()
        if prior.request_hash != digest or not row or row[2].id != prior.execution_request_id:
            raise changed()
        return view(row[0], row[2])
    from app.services.moldy_access_run import require_main_action

    await require_main_action(db, ctx, "build", run=run)
    row = (await db.execute(query)).first()
    if row and row[1] == run.id:
        wid, _, session = row
    else:
        if row and row[2].status not in {BuilderStatus.COMPLETED, BuilderStatus.FAILED}:
            raise changed()
        if run.id != await latest_instruction(db, ctx, cid):
            raise changed()
        work = MoldyWork(
            **owner(ctx),
            conversation_id=data.main.main_conversation_id,
            main_generation=data.main.main_generation,
            execution_mode="builder",
            operation=data.operation,
            state="running",
        )
        db.add(work)
        await db.flush()
        wid = work.id
        session = await create_session(db, ctx, safe, client_request_id=uuid4(), commit_now=False)
        db.add(
            MoldyStep(
                **owner(ctx),
                work_id=wid,
                step_key="draft",
                state="running",
                args_ref=before.source,
                target_version=str(before.revision),
                original_run_id=run.id,
                source_ref=session.id,
                policy_ref=before.policy,
            )
        )
    db.add(
        MoldyRequest(
            **owner(ctx),
            operation=data.operation,
            request_id=data.request_id,
            request_hash=digest,
            target_id=wid,
            main_generation=data.main.main_generation,
            execution_request_id=session.id,
        )
    )
    result = view(wid, session)
    await db.commit()
    return result
