"""Read-only analytics. Authority comes from the live session on every request."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as DatabaseTimeout
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.analytics import resolve
from app.authz.org_context import OrgContext
from app.authz.policies import SELF, authz_policy
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context
from app.exceptions import AppError
from app.schemas.analytics import Agents, Costs, Filters, Runs
from app.services.analytics.reports import report

router = APIRouter(prefix="/api/analytics/v1", tags=["analytics"])


class Reader:
    def __init__(
        self,
        response: Response,
        request: Request,
        db: AsyncSession = Depends(get_db),
        ctx: OrgContext = Depends(get_org_context),
        user: CurrentUser = Depends(get_current_user),
        authz: AuthzService = Depends(get_authz),
    ):
        if any(len(request.query_params.getlist(key)) > 1 for key in request.query_params):
            raise AppError(
                code="invalid_filter", message="같은 조건은 한 번만 선택해 주세요.", status=422
            )
        response.headers["Cache-Control"] = "private, no-store"
        self.db, self.ctx, self.user, self.authz = db, ctx, user, authz

    async def read(self, q: Filters, view: str, agent: UUID | None = None):
        try:
            access = await resolve(self.db, self.ctx, self.authz, q, agent, self.user)
            return await report(self.db, access, q, view)
        except (OperationalError, DatabaseTimeout) as error:
            raise AppError(
                code="analytics_unavailable", message="잠시 후 다시 조회해 주세요.", status=503
            ) from error


Session = Annotated[Reader, Depends()]


@router.get("/agents/{agent_id}/performance")
@authz_policy(SELF)
async def performance(agent_id: UUID, q: Annotated[Filters, Query()], reader: Session):
    return await reader.read(q, "performance", agent_id)


@router.get("/agents/{agent_id}/runs")
@authz_policy(SELF)
async def runs(agent_id: UUID, q: Annotated[Runs, Query()], reader: Session):
    return await reader.read(q, "runs", agent_id)


@router.get("/overview")
@authz_policy(SELF)
async def overview(q: Annotated[Filters, Query()], reader: Session):
    return await reader.read(q, "overview")


@router.get("/agents")
@authz_policy(SELF)
async def agents(q: Annotated[Agents, Query()], reader: Session):
    return await reader.read(q, "agents")


@router.get("/organizations")
@authz_policy(SELF)
async def organizations(q: Annotated[Filters, Query()], reader: Session):
    return await reader.read(q, "organizations")


@router.get("/costs")
@authz_policy(SELF)
async def costs(q: Annotated[Costs, Query()], reader: Session):
    return await reader.read(q, "costs")
