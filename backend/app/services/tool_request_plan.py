from enum import IntEnum
from typing import Any, Final
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import utc
from app.config import settings
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.execution_contract import ExecutionRequest
from app.models.organization import Organization
from app.models.tool_request_plan import ToolRequestPlan
from app.services.execution_contract.identity import ContractError

CONTINUED: Final = "continued"


class BasicVersion(IntEnum):
    LEGACY = 1
    FULL = 2
    CALENDAR_ONLY = 3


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


async def _zone_of_the_last_request(db: AsyncSession, conversation_id: UUID) -> str | None:
    basis = await db.scalar(
        select(ConversationRun.metadata_json["basic_tools_v2"])
        .where(
            ConversationRun.conversation_id == conversation_id,
            ConversationRun.execution_contract_version.is_not(None),
        )
        .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
        .limit(1)
    )
    return basis[2] if basis else None


async def continued_tools(db: AsyncSession, queued: ConversationRunInput) -> dict[str, Any]:
    """The date tools of a run that has no request of its own, so that the model is sent
    what the conversation's last request was sent."""
    zone = await _zone_of_the_last_request(db, queued.conversation_id)
    if not zone or not settings.basic_tools_v2:
        return {}
    accepted = utc(queued.created_at).isoformat()
    calculator = not settings.calculator_disabled
    return {"basic_tools_v2": [str(queued.id), accepted, zone, calculator, CONTINUED]}


def continues_a_request(run: ConversationRun) -> bool:
    return (run.metadata_json or {}).get("basic_tools_v2", [])[4:] == [CONTINUED]


async def pin_tools(
    db: AsyncSession, req: ExecutionRequest, *, conversation_id: UUID | None = None
) -> None:
    """``conversation_id`` is given for a run that no browser asked for."""
    if not req.org_id or not req.caller_user_id:
        raise ContractError("scope_mismatch")
    basic = BasicVersion.LEGACY
    if settings.basic_tools_v2:
        basic = BasicVersion.CALENDAR_ONLY if settings.calculator_disabled else BasicVersion.FULL
        last = await _zone_of_the_last_request(db, conversation_id) if conversation_id else None
        req.timezone = last or await calendar_zone(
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
            basic_version=basic,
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
        or plan.basic_version not in tuple(BasicVersion)
        or plan.search_version not in (1, 2)
    ):
        raise ContractError("unsupported")
    metadata = dict(run.metadata_json or {})
    if plan.basic_version != BasicVersion.LEGACY:
        metadata["basic_tools_v2"] = [
            str(req.request_id),
            utc(req.accepted_at).isoformat(),
            req.timezone,
            plan.basic_version == BasicVersion.FULL,
        ]
    if plan.search_version == 2:
        metadata["search_version"] = 2
    run.metadata_json = metadata
