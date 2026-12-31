from enum import IntEnum
from typing import Any, Final
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import utc
from app.authz.org_context import OrgContext
from app.authz.room_execution_context import RoomExecutionContext
from app.config import settings
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.execution_contract import ExecutionRequest
from app.models.organization import Organization
from app.models.tool_request_plan import ToolRequestPlan
from app.services.execution_contract.identity import ContractError

UNPLANNED: Final = "unplanned"
"""The ``skill_policy_mode`` of a run nobody asked for, in a chat whose requests are held to
``enforce``: it reads the same skills, and runs their scripts without a plan of its own."""
CONTINUES: Final = "continues_a_request"
MAIN_VIEW: Final = "moldy_main_view_v1"
"""A run of the main chat that is told of the main chat's tools and may use none of them."""
RESUMED: Final = ("basic_tools_v2", CONTINUES, "skill_policy_mode")
"""What a run that carries the person's answer keeps of the run that asked."""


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


async def _last_request(db: AsyncSession, conversation_id: UUID) -> dict[str, Any] | None:
    """What the last run that was asked for was pinned to; ``None`` when there is none."""
    last = (
        await db.execute(
            select(ConversationRun.metadata_json)
            .where(
                ConversationRun.conversation_id == conversation_id,
                ConversationRun.execution_contract_version.is_not(None),
            )
            .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
            .limit(1)
        )
    ).first()
    return None if last is None else last[0] or {}


def _zone(last: dict[str, Any] | None) -> str | None:
    basis = (last or {}).get("basic_tools_v2")
    return basis[2] if basis else None


async def continue_request(
    db: AsyncSession, queued: ConversationRunInput, run: ConversationRun, context: OrgContext
) -> None:
    """Pin a run that has no request of its own to what the conversation's last request was
    pinned to, so that the model is sent the same tools and skills. A conversation without
    one is judged by today's settings, and skills are always held to the stricter of the two."""
    from app.models.conversation import Conversation
    from app.models.organization import Tenant
    from app.services.company_execution_settings import skill_mode
    from app.tenancy.limit_usage import company_timezone

    last = await _last_request(db, queued.conversation_id)
    tenant = await db.get_one(Tenant, context.tenant_id)
    today = skill_mode(tenant, await db.get_one(Conversation, queued.conversation_id))
    if last is None:
        zone = await calendar_zone(
            db, context.user_id, context.org_id, None, company_timezone(tenant.settings).key
        )
    else:
        zone = _zone(last)
    metadata = {**(run.metadata_json or {}), CONTINUES: True}
    if "enforce" in (today, (last or {}).get("skill_policy_mode")):
        metadata["skill_policy_mode"] = UNPLANNED
    if zone and settings.basic_tools_v2:
        accepted = utc(queued.created_at).isoformat()
        metadata["basic_tools_v2"] = [
            str(queued.id),
            accepted,
            zone,
            not settings.calculator_disabled,
        ]
    run.metadata_json = metadata


async def pin_room_clock(
    db: AsyncSession, run: ConversationRun, context: RoomExecutionContext
) -> None:
    """Pin a turn of a Room chat to when it was asked for and to the zone the chat began with."""
    from app.models.organization import Tenant
    from app.models.room_work import RoomAssignment
    from app.tenancy.limit_usage import company_timezone

    if not settings.basic_tools_v2:
        return
    last = await db.scalar(
        select(ConversationRun.metadata_json)
        .where(
            ConversationRun.conversation_id == context.conversation_id, ConversationRun.id != run.id
        )
        .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
        .limit(1)
    )
    tenant = await db.get_one(Tenant, context.tenant_id)
    zone = _zone(last) or await calendar_zone(
        db, context.user_id, context.org_id, None, company_timezone(tenant.settings).key
    )
    attempt = await db.get_one(RoomAssignment, context.assignment_id)
    run.metadata_json = {
        **(run.metadata_json or {}),
        "basic_tools_v2": [
            str(attempt.id),
            utc(attempt.created_at).isoformat(),
            zone,
            not settings.calculator_disabled,
        ],
    }


def continues_a_request(run: ConversationRun) -> bool:
    return (run.metadata_json or {}).get(CONTINUES) is True


async def pin_tools(
    db: AsyncSession, req: ExecutionRequest, *, conversation_id: UUID | None = None
) -> None:
    """``conversation_id`` is given for a run that no browser asked for."""
    if not req.org_id or not req.caller_user_id:
        raise ContractError("scope_mismatch")
    basic = BasicVersion.LEGACY
    if settings.basic_tools_v2:
        basic = BasicVersion.CALENDAR_ONLY if settings.calculator_disabled else BasicVersion.FULL
        last = await _last_request(db, conversation_id) if conversation_id else None
        req.timezone = _zone(last) or await calendar_zone(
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
