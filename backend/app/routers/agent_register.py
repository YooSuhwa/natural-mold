from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.policies import SELF, authz_policy
from app.dependencies import get_db
from app.routers.tenant_audit import tenant_audit_context
from app.services.agent_register import register_csv
from app.tenancy.context import TenantContext

router = APIRouter(prefix="/api/tenants/{tenant_id}", tags=["company administration"])


@router.get(
    "/agent-register",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {"schema": {"type": "string", "format": "binary"}}}}},
)
@authz_policy(SELF)
async def download_agent_register(
    context: TenantContext = Depends(tenant_audit_context),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    return StreamingResponse(
        register_csv(db, context),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="agent-register.csv"'},
    )
