from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import utc
from app.config import settings
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import ExecutionRequest
from app.models.organization import Organization
from app.models.tool_request_plan import ToolRequestPlan
from app.services.execution_contract.identity import ContractError


async def calendar_zone(
    db: AsyncSession, user_id: UUID, org_id: UUID, browser: str | None, fallback: str
) -> str:
    from app.models.user import User

    user = await db.get_one(User, user_id)
    org = await db.get_one(Organization, org_id)
    name = (
        (user.preferences or {}).get("execution_timezone")
        or browser
        or (org.settings or {}).get("default_timezone")
        or fallback
    )
    return ZoneInfo(str(name)).key


async def pin_tools(db: AsyncSession, req: ExecutionRequest) -> None:
    if not req.org_id:
        raise ContractError("scope_mismatch")
    if settings.basic_tools_v2:
        req.timezone = await calendar_zone(
            db, req.caller_user_id, req.org_id, db.info.get("browser_timezone"), req.timezone
        )
    version = None
    if settings.research_company_keys:
        from app.models.organization import Tenant
        from app.services.search_credentials import policy_digest

        version = await policy_digest(
            db, await db.get_one(Tenant, req.tenant_id), await db.get_one(Organization, req.org_id)
        )
    db.add(
        ToolRequestPlan(
            tenant_id=req.tenant_id,
            org_id=req.org_id,
            request_id=req.request_id,
            basic_version=2 if settings.basic_tools_v2 else 1,
            search_digest=version,
            search_version=2 if settings.research_company_keys else 1,
        )
    )
    await db.flush()


async def apply_tools(db: AsyncSession, req: ExecutionRequest, run: ConversationRun) -> None:
    plan = await db.get(ToolRequestPlan, req.request_id)
    if not plan:
        return
    if (
        (plan.org_id, plan.tenant_id) != (run.org_id, run.tenant_id)
        or plan.basic_version not in (1, 2)
        or plan.search_version not in (1, 2)
    ):
        raise ContractError("unsupported")
    metadata = dict(run.metadata_json or {})
    if plan.basic_version == 2:
        metadata["basic_tools_v2"] = [
            str(req.request_id),
            utc(req.accepted_at).isoformat(),
            req.timezone,
        ]
    if plan.search_version == 2:
        metadata["search_version"] = 2
    run.metadata_json = metadata
