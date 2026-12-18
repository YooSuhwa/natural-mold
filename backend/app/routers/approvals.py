"""Approval inbox API (feature plan v2 순번 13, 17.2). Every route is ``SELF``.

* ``GET /api/approvals?status=pending|done``: the caller's requests to decide, in the
  current organization; newest first (pending: soonest to expire first). With
  ``parent_conversation_id``: only the requests of the background tasks that conversation
  started, so the conversation can show them where the work was asked for.
* ``GET /api/approvals/pending-count``: ``{"count": n}`` for the navigation badge.
* ``POST /api/approvals/{id}/decision``: one decision per action; resumes the run.
* ``GET /api/approvals/runs?state=running|waiting|failed``: the run status tab (my runs
  and my agents' runs).

Another person's request answers 404. A request already decided (here or in the chat),
expired, or whose run no longer waits with the same arguments answers 409.
"""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import inbox, run_status, service
from app.approvals.execution_access import image_choice
from app.approvals.room_visibility import approval_views
from app.authz.org_context import OrgContext
from app.authz.policies import SELF, authz_policy
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context, verify_csrf
from app.exceptions import NotFoundError
from app.schemas.approval import (
    ApprovalPage,
    ApprovalView,
    InboxDecisionRequest,
    PendingCount,
    RunStatusPage,
    RunStatusView,
)

router = APIRouter(prefix="/api/approvals", tags=["approvals"])


@router.get("", response_model=ApprovalPage)
@authz_policy(SELF)
async def list_approvals(
    status: Literal["pending", "done"] = "pending",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    parent_conversation_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> ApprovalPage:
    rows = await service.list_for_decider(
        db,
        context,
        pending=status == "pending",
        limit=limit,
        parent_conversation_id=parent_conversation_id,
    )
    return ApprovalPage(items=await approval_views(db, rows, viewer=context))


@router.get("/pending-count", response_model=PendingCount)
@authz_policy(SELF)
async def pending_count(
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> PendingCount:
    return PendingCount(count=await service.pending_count(db, context))


@router.post("/{approval_id}/decision", response_model=ApprovalView)
@authz_policy(SELF)
async def decide_approval(
    approval_id: UUID,
    body: InboxDecisionRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _csrf: None = Depends(verify_csrf),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> ApprovalView:
    try:
        row = await inbox.decide(
            db,
            approval_id=approval_id,
            decisions=[d.model_dump(exclude_none=True) for d in body.decisions],
            user=user,
            context=context,
            request=request,
        )
    except inbox.InboxError as exc:
        raise exc.as_app_error() from exc
    views = await approval_views(db, [row], viewer=context)
    if not views:
        raise NotFoundError("approval_not_found", "approval request not found")
    return views[0]


@router.get("/runs", response_model=RunStatusPage)
@authz_policy(SELF)
async def list_run_status(
    state: Literal["running", "waiting", "failed"] = "running",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> RunStatusPage:
    items = await run_status.list_runs(db, context, state=state, limit=limit)
    return RunStatusPage(items=[RunStatusView.model_validate(item) for item in items])


class ImageChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batch_id: UUID
    digest: str = Field(pattern="^[a-f0-9]{64}$")


class PreparedImages(ImageChoice):
    cost: dict[str, Any]


@router.get("/runs/{run_id}/prepared-images", response_model=PreparedImages | None)
@authz_policy(SELF)
async def prepared_images(
    run_id: UUID, db: AsyncSession = Depends(get_db), context: OrgContext = Depends(get_org_context)
):
    return await image_choice(db, context, run_id)


@router.post("/runs/{run_id}/prepared-images")
@authz_policy(SELF)
async def accept_images(
    run_id: UUID,
    body: ImageChoice,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> dict[str, bool]:
    await image_choice(db, context, run_id, (body.batch_id, body.digest))
    return {"accepted": True}
