"""Remind current maintainers once per credential expiry, without opening a key."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.credential_notice_scope import platform_notice_recipients
from app.authz.notifications import Target, notify, resource_managers
from app.authz.org_context import OrgContext
from app.authz.usage_limit_queries import company_admins
from app.config import settings
from app.credentials.service import OAUTH_DEFINITIONS
from app.models.credential import Credential
from app.models.notification import Notification
from app.models.user import User

TARGET = "credential_expiry"


async def _managers(
    db: AsyncSession,
    credential: Credential,
) -> AsyncIterator[tuple[UUID, UUID, UUID | None, str]]:
    tenant_id, org_id = credential.tenant_id, credential.org_id
    if credential.scope == "personal" and tenant_id and org_id:
        for user_id in await resource_managers(
            db, org_id, "credential", credential.id, mode=settings.authz_mode
        ):
            yield user_id, tenant_id, org_id, "/credentials"
    elif credential.scope == "tenant" and tenant_id and org_id is None:
        admins = await company_admins(db, tenant_id)
        for user_id in await db.scalars(
            select(User.id).where(User.id.in_(admins), User.is_active.is_(True))
        ):
            yield user_id, tenant_id, None, "/settings/company/models?tab=credentials"
    elif credential.is_system and tenant_id is None and org_id is None:
        async for user_id, workspace, org in platform_notice_recipients(db):
            yield user_id, workspace, org, "/settings/system-credentials"


async def visible(db: AsyncSession, ctx: OrgContext, row: Notification) -> bool:
    """Do not disclose a saved label, link or date if management rights have changed."""
    credential = await db.get(Credential, row.target_id) if row.target_id else None
    if (
        credential is None
        or not credential.expires_on
        or credential.status != "active"
        or credential.expires_on.isoformat() != (row.payload or {}).get("expires_on")
    ):
        return False
    async for user_id, tenant_id, org_id, _ in _managers(db, credential):
        if (
            user_id == ctx.user_id
            and tenant_id == ctx.tenant_id
            and (org_id is None or org_id == ctx.org_id)
        ):
            return True
    return False


async def remind(db: AsyncSession, *, today: date | None = None) -> None:
    start = today or datetime.now(UTC).date()
    query = (
        select(Credential)
        .where(
            Credential.expires_on.between(start, start + timedelta(days=30)),
            Credential.status == "active",
            Credential.definition_key.not_in(OAUTH_DEFINITIONS),
        )
        .order_by(Credential.id)
    )
    for credential in await db.scalars(query):
        await remind_if_due(db, credential, today=start)


async def remind_if_due(
    db: AsyncSession, credential: Credential, *, today: date | None = None
) -> None:
    """A key saved inside the warning window may expire before the next daily sweep."""
    start = today or datetime.now(UTC).date()
    end = credential.expires_on
    if (
        end is None
        or credential.status != "active"
        or credential.definition_key in OAUTH_DEFINITIONS
        or not start <= end <= start + timedelta(days=30)
    ):
        return
    async for user_id, tenant_id, org_id, link in _managers(db, credential):
        await notify(
            db,
            kind="connection.owner_needed",
            recipients=[user_id],
            tenant_id=tenant_id,
            org_id=org_id,
            target=Target(TARGET, credential.id, credential.name),
            link=link,
            payload={"expires_on": end.isoformat()},
        )
