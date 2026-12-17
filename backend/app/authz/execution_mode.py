"""Chat v1 defaults to all organizations. An explicit allowlist narrows enrollment."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.config import settings
from app.database import is_postgres, session_org, session_tenant


def trial(tenant: UUID, org: UUID) -> bool:
    targets = settings.execution_contract_trials
    return bool(tenant and org) and (targets is None or org in targets.get(tenant, ()))


async def enroll_new_chat(db: AsyncSession, context: OrgContext) -> bool:
    """Only new requests consult the rollout choice. Resumes keep their recorded contract."""
    from app.feature_settings import CHAT_EXECUTION_CONTRACT, effective_setting

    if settings.execution_contract_mode == "off" or not trial(context.tenant_id, context.org_id):
        return False
    return (await effective_setting(db, CHAT_EXECUTION_CONTRACT, context)).value is True


def available(tenant: UUID, org: UUID) -> bool:
    return trial(tenant, org) and company_available(tenant)


def company_available(tenant: UUID) -> bool:
    """Company-level display only. Runtime checks require a specific organization."""
    targets = settings.execution_contract_trials
    return (
        settings.execution_contract_mode == "enforce"
        and (targets is None or bool(targets.get(tenant)))
        and settings.execution_contract_worker_version == 1
        and not settings.execution_contract_stopped
    )


def require_enabled(tenant: UUID, org: UUID) -> None:
    if not available(tenant, org):
        raise HTTPException(409, "이 요청의 실행이 일시 중지되었습니다.")


async def bind_org(db: AsyncSession, tenant: UUID, org: UUID) -> None:
    """A tenant-only queue worker has resolved and locked the conversation's organization."""
    if session_tenant(db) not in {None, tenant} or session_org(db) not in {None, org}:
        raise HTTPException(404, "대화를 찾을 수 없습니다.")
    if not is_postgres(db):
        return
    if session_org(db) is None:
        current = await db.scalar(text("SELECT current_setting('app.org_id',true)"))
        if current and current != str(org):
            raise HTTPException(404, "대화를 찾을 수 없습니다.")
        await db.execute(text("SELECT set_config('app.org_id',:org,true)"), {"org": str(org)})
    if settings.execution_contract_worker_version == 1 and (
        settings.execution_contract_mode != "enforce" or settings.execution_contract_stopped
    ):
        await db.execute(text("SELECT set_config('app.execution_worker','1',true)"))
