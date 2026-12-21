from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request, Response
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.async_tasks.service import handed
from app.authz.org_context import OrgContext
from app.authz.policies import CAP, PRIVATE, authz_policy
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.conversation_runs.jobs import enqueue_run
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context, verify_csrf
from app.schemas.moldy import (
    AccessPreview,
    AccessPreviewRequest,
    AccessResult,
    AccessUpdate,
    BriefingRequest,
    BriefingResponse,
    BuildRequest,
    BuildView,
    CandidatePage,
    CandidateSearch,
    DelegationRequest,
    DelegationView,
    DraftPage,
    DraftText,
    HistoryPage,
    HistoryRequest,
    Home,
    HomeStarters,
    LinkRequest,
    LinkView,
    Session,
    SessionRequest,
    WorkAction,
    WorkPage,
    WorkRequest,
    WorkView,
)
from app.schemas.moldy_private import OpenTab, PrivateTurn, ReleaseTab, Snapshot, StartPrivate
from app.services import (
    moldy_access,
    moldy_drafts,
    moldy_private,
    moldy_private_turn,
    moldy_sessions,
    moldy_tasks,
)
from app.services.conversation_audit_service import record_conversation_audit
from app.services.conversation_run_queue_launch import launch_claimed_input

router = APIRouter(prefix="/api/moldy", tags=["moldy"])


@router.get("/home")
@authz_policy(PRIVATE("conversations"))
async def get_home(
    response: Response,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> Home:
    response.headers["Cache-Control"] = "no-store"
    return await moldy_sessions.home(db, context, authz, user.login_session_id)


@router.get("/home/starters")
@authz_policy(PRIVATE("conversations"))
async def get_home_starters(
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> HomeStarters:
    from app.services.moldy_starters import starters

    response.headers["Cache-Control"] = "no-store"
    return await starters(db, context, authz)


@router.post("/sessions")
@authz_policy(PRIVATE("conversations"))
async def open_session(
    data: SessionRequest,
    response: Response,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
    _csrf: None = Depends(verify_csrf),
) -> Session:
    response.headers["Cache-Control"] = "no-store"
    return await moldy_sessions.start_session(db, context, authz, data, user.login_session_id)


@router.get("/drafts")
@authz_policy(PRIVATE("conversations"))
async def saved_drafts(
    response: Response,
    cursor: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> DraftPage:
    response.headers["Cache-Control"] = "no-store"
    return await moldy_drafts.list_drafts(db, context, authz, cursor)


@router.get("/drafts/{draft_id}")
@authz_policy(PRIVATE("conversations"))
async def read_saved_draft(
    draft_id: UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> DraftText:
    response.headers["Cache-Control"] = "no-store"
    return await moldy_drafts.open_draft(db, context, authz, draft_id)


@router.post("/access/preview")
@authz_policy(PRIVATE("conversations"))
async def preview_access(
    data: AccessPreviewRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    user: CurrentUser = Depends(get_current_user),
    authz: AuthzService = Depends(get_authz),
    _csrf: None = Depends(verify_csrf),
) -> AccessPreview:
    response.headers["Cache-Control"] = "no-store"
    return await moldy_access.preview(db, context, authz, user.login_session_id, data)


@router.put("/access")
@authz_policy(PRIVATE("conversations"))
async def change_access(
    data: AccessUpdate,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    user: CurrentUser = Depends(get_current_user),
    authz: AuthzService = Depends(get_authz),
    _csrf: None = Depends(verify_csrf),
) -> AccessResult:
    response.headers["Cache-Control"] = "no-store"
    return await moldy_access.change(db, context, authz, user.login_session_id, data)


@router.post(
    "/work", status_code=201, responses={200: {"model": WorkView}, 202: {"model": WorkView}}
)
@authz_policy(PRIVATE("conversations"))
async def start_work(
    data: WorkRequest,
    request: Request,
    response: Response,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
) -> WorkView:
    response.headers["Cache-Control"] = "no-store"
    worker = await handed()
    result, accepted = await moldy_tasks.start_task(db, context, data)
    if not accepted:
        response.status_code = 200
        return result
    if isinstance(accepted, moldy_tasks.WaitingTurn):
        await record_conversation_audit(
            db,
            user=user,
            request=request,
            action="conversation.independent_job_create",
            conversation_id=data.conversation_id,
            agent_id=accepted.agent_id,
            metadata={
                "work_id": str(result.work_id),
                "parent_run_id": str(data.typed_args.instruction_ref),
            },
        )
        await db.commit()
        response.status_code = 202
        return result
    await record_conversation_audit(
        db,
        user=user,
        request=request,
        action="conversation.independent_job_create",
        conversation_id=data.conversation_id,
        agent_id=accepted.job.parent_agent_id,
        metadata={"job_id": str(accepted.job.id), "parent_run_id": str(accepted.job.parent_run_id)},
    )
    if accepted.input_id and worker:
        await enqueue_run(db, context, run_id=accepted.job.child_run_id, input_id=accepted.input_id)
    await db.commit()
    if accepted.input_id and not worker:
        background.add_task(launch_claimed_input, accepted.input_id)
    return result


@router.get("/work")
@authz_policy(PRIVATE("conversations"))
async def list_work(
    response: Response,
    cursor: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> WorkPage:
    response.headers["Cache-Control"] = "no-store"
    return await moldy_tasks.work_page(db, context, cursor)


@router.get("/work/{work_id}")
@authz_policy(PRIVATE("conversations"))
async def get_work(
    work_id: UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> WorkView:
    response.headers["Cache-Control"] = "no-store"
    return await moldy_tasks.work_detail(db, context, work_id)


@router.post("/work/{work_id}/actions")
@authz_policy(PRIVATE("conversations"))
async def act_on_work(
    work_id: UUID,
    data: WorkAction,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
) -> WorkView:
    from app.services.conversation_run_worker import get_run_task_registry

    response.headers["Cache-Control"] = "no-store"
    if data.action == "update":
        from app.services.moldy_work_updates import update

        view = await update(db, context, work_id, data)
        await db.commit()
        return view
    view, stop, record = await moldy_tasks.apply_action(db, context, work_id, data)
    if record and data.action == "cancel":
        await record_conversation_audit(
            db,
            user=user,
            request=request,
            action="conversation.independent_job_cancel",
            conversation_id=data.main.main_conversation_id,
            agent_id=None,
            metadata={"job_id": str(view.steps[0].independent_job_id)}
            if view.steps[0].independent_job_id
            else {"work_id": str(view.work_id)},
        )
    await db.commit()
    if stop:
        get_run_task_registry().request_cancel(stop, reason="stop")
    return view


@router.post("/history")
@authz_policy(PRIVATE("conversations"))
async def main_history(
    data: HistoryRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> HistoryPage:
    from app.agent_runtime.moldy_platform import ReadRequest
    from app.authz.conversation_scope import require_private_conversation
    from app.services.moldy_context import resolve_main_target
    from app.services.moldy_history import lookup

    response.headers["Cache-Control"] = "no-store"
    await resolve_main_target(db, context, data.conversation_id, data.main)
    conversation = await require_private_conversation(db, data.conversation_id, context)
    result = await lookup(
        db,
        context,
        conversation,
        data.main,
        ReadRequest(
            kind="history" if data.kind == "timeline" else data.kind,
            query=data.query,
            cursor=data.cursor,
        ),
        timeline=data.kind == "timeline",
        focus=data.focus or "",
    )
    page = HistoryPage(
        **data.main.model_dump(), execution_conversation_id=data.conversation_id, **result
    )
    await db.commit()
    return page


@router.post("/candidates/search")
@authz_policy(PRIVATE("conversations"))
async def search_candidates(
    data: CandidateSearch,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
    _csrf: None = Depends(verify_csrf),
) -> CandidatePage:
    from app.services.moldy_candidates import search

    response.headers["Cache-Control"] = "no-store"
    return await search(db, context, authz, data)


@router.post("/builds")
@authz_policy(CAP("cap_create_agent"))
async def draft_agent(
    data: BuildRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
    _csrf: None = Depends(verify_csrf),
) -> BuildView:
    from app.services.moldy_builder import draft

    response.headers["Cache-Control"] = "no-store"
    return await draft(db, context, authz, data)


@router.post("/briefings")
@authz_policy(PRIVATE("conversations"))
async def briefing(
    data: BriefingRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
    _csrf: None = Depends(verify_csrf),
) -> BriefingResponse:
    from app.services.moldy_briefings import command

    response.headers["Cache-Control"] = "no-store"
    return await command(db, context, authz, data)


@router.post("/delegations")
@authz_policy(PRIVATE("conversations"))
async def delegate(
    data: DelegationRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
    _csrf: None = Depends(verify_csrf),
) -> DelegationView:
    from app.services.moldy_delegations import review

    response.headers["Cache-Control"] = "no-store"
    return await review(db, context, authz, data)


@router.post("/private/sessions")
@authz_policy(PRIVATE("conversations"))
async def private_start(
    data: StartPrivate,
    authz: AuthzService = Depends(get_authz),
    _csrf: None = Depends(verify_csrf),
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> OpenTab:
    return await moldy_private.start(db, context, user.login_session_id, data.model_id, authz)


@router.delete("/private/sessions/{session_id}")
@authz_policy(PRIVATE("conversations"))
async def private_close(
    session_id: UUID,
    token: SecretStr = Header(alias="X-Moldy-Private-Tab", min_length=32, max_length=128),
    _csrf: None = Depends(verify_csrf),
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> None:
    row = await moldy_private.tab(
        db, context, user.login_session_id, session_id, token, closing=True
    )
    await db.delete(row)
    await db.commit()


@router.get("/private/sessions/{session_id}/snapshot")
@authz_policy(PRIVATE("conversations"))
async def private_snapshot(
    session_id: UUID,
    token: SecretStr = Header(alias="X-Moldy-Private-Tab", min_length=32, max_length=128),
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> Snapshot:
    return moldy_private.snapshot(
        await moldy_private.tab(db, context, user.login_session_id, session_id, token)
    )


@router.post("/private/sessions/{session_id}/release")
@authz_policy(PRIVATE("conversations"))
async def private_release(
    data: ReleaseTab,
    session_id: UUID,
    token: SecretStr = Header(alias="X-Moldy-Private-Tab", min_length=32, max_length=128),
    _csrf: None = Depends(verify_csrf),
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> None:
    row = await moldy_private.tab(
        db, context, user.login_session_id, session_id, token, closing=True
    )
    await moldy_private.release(db, row, data.resume)


@router.post("/private/sessions/{session_id}/resume")
@authz_policy(PRIVATE("conversations"))
async def private_resume(
    session_id: UUID,
    token: SecretStr = Header(alias="X-Moldy-Private-Tab", min_length=32, max_length=128),
    _csrf: None = Depends(verify_csrf),
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> OpenTab:
    row = await moldy_private.tab(
        db, context, user.login_session_id, session_id, token, resume=True
    )
    return await moldy_private.assign(db, row)


@router.post("/private/sessions/{session_id}/runs")
@authz_policy(PRIVATE("conversations"))
async def private_turn(
    data: PrivateTurn,
    session_id: UUID,
    token: SecretStr = Header(alias="X-Moldy-Private-Tab", min_length=32, max_length=128),
    authz: AuthzService = Depends(get_authz),
    _csrf: None = Depends(verify_csrf),
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> Snapshot:
    return await moldy_private_turn.send(
        db, context, authz, user.login_session_id, session_id, token, data
    )


@router.post("/links")
@authz_policy(PRIVATE("conversations"))
async def review_link(
    data: LinkRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
    _csrf: None = Depends(verify_csrf),
) -> LinkView:
    from app.services.moldy_links import change_link

    response.headers["Cache-Control"] = "no-store"
    return await change_link(db, context, authz, data)
