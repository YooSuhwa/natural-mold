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

from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import inbox, run_status, service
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


async def _image_choice(db, context, run_id, choice=None):
    from app.agent_runtime import execution_plans as plans
    from app.agent_runtime import skill_images as images
    from app.chat_recovery.fence import RunOwnershipLost, fence_for_run
    from app.exceptions import ConflictError
    from app.models.conversation_run import ConversationRun
    from app.services.execution_contract.identity import ContractError

    run = await db.scalar(
        select(ConversationRun).filter_by(
            id=run_id,
            tenant_id=context.tenant_id,
            org_id=context.org_id,
            user_id=context.user_id,
            status="running",
            is_active=True,
        )
    )
    try:
        plans.require(run)
        fence = fence_for_run(run)
        plans.require(fence.skill_policy_mode == "enforce")
        if choice:
            await images.preauthorize(db, fence, choice.batch_id, context.user_id, choice.digest)
            await db.commit()
            return None
        actor, _, _ = await plans.authorize(db, fence, "prepare")
        await plans.check_company_access(db, fence)
        batch = await images.opened(db, fence, actor)
        plans.require(
            batch and batch.state == "prepared" and images.utc(batch.expires_at) > datetime.now(UTC)
        )
        group = await images.items(db, batch)
        plans.require(len(group) == 2 and all(i.state == "unused" for i in group))
        service = images.provider(fence)
        quote = {
            "batch_id": str(batch.batch_id),
            "items": [i.fingerprint for i in group],
            "max_total": format(batch.maximum, ".8f"),
            "provider": service.name,
            "model": service.model,
        }
        cost = await images.preview(db, quote, batch.expires_at)
        plans.require(
            all(
                i.get("provider") == service.name and i.get("model") == service.model
                for i in cost["items"]
            )
        )
        bound = images.consent_digest(batch, group)
        return {
            "batch_id": str(batch.batch_id),
            "digest": bound,
            "cost": {**cost, "action_index": 0},
        }
    except (ContractError, RunOwnershipLost) as exc:
        if choice:
            raise ConflictError(
                "skill_plan_changed", "요청 정보가 달라졌어요. 다시 확인해 주세요."
            ) from exc
        return None


@router.get("/runs/{run_id}/prepared-images", response_model=PreparedImages | None)
@authz_policy(SELF)
async def prepared_images(
    run_id: UUID, db: AsyncSession = Depends(get_db), context: OrgContext = Depends(get_org_context)
):
    return await _image_choice(db, context, run_id)


@router.post("/runs/{run_id}/prepared-images")
@authz_policy(SELF)
async def accept_images(
    run_id: UUID,
    body: ImageChoice,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> dict[str, bool]:
    await _image_choice(db, context, run_id, body)
    return {"accepted": True}
