"""Notify the current owner of a chat key that has run out of credit."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.notifications import Target, notify
from app.authz.org_administrators import active_org_user_ids
from app.authz.org_context import OrgContext
from app.authz.usage_limit_queries import company_admins
from app.credentials.service import PROVIDER_TO_DEFINITION_KEY
from app.database import SessionTenant, tenant_session
from app.models.credential import Credential
from app.models.notification import Notification
from app.models.user import User

logger = logging.getLogger(__name__)
TARGET = "credential_quota"


@dataclass(frozen=True, slots=True)
class _Owners:
    ids: set[UUID]
    name: str
    link: str
    org_id: UUID | None


async def _owners(
    db: AsyncSession,
    tenant_id: UUID,
    org_id: UUID | None,
    credential_id: UUID,
    *,
    provider: str | None = None,
) -> _Owners | None:
    """Chat binds personal or company keys. Never read the key material."""
    row = (
        await db.execute(
            select(
                Credential.user_id,
                Credential.org_id,
                Credential.name,
                Credential.scope,
                Credential.definition_key,
            ).where(
                Credential.id == credential_id,
                Credential.tenant_id == tenant_id,
                Credential.status == "active",
                Credential.definition_key.in_(PROVIDER_TO_DEFINITION_KEY.values()),
            )
        )
    ).one_or_none()
    if (
        row is None
        or provider is not None
        and row.definition_key != PROVIDER_TO_DEFINITION_KEY.get(provider)
    ):
        return None
    if row.scope == "personal" and row.user_id and org_id and row.org_id == org_id:
        owners = {row.user_id}
        link = "/credentials"
    elif row.scope == "tenant" and row.org_id is None:
        owners = await company_admins(db, tenant_id)
        link = "/settings/company/models?tab=credentials"
    else:
        return None
    active = select(User.id).where(User.id.in_(owners), User.is_active.is_(True))
    if row.org_id is not None:
        active = active.where(User.id.in_(active_org_user_ids(row.org_id, tenant_id)))
    return _Owners(set(await db.scalars(active)), row.name, link, row.org_id)


async def visible(db: AsyncSession, ctx: OrgContext, row: Notification) -> bool:
    if not row.target_id or row.tenant_id != ctx.tenant_id or row.user_id != ctx.user_id:
        return False
    owners = await _owners(db, ctx.tenant_id, ctx.org_id, row.target_id)
    return bool(owners and owners.org_id == row.org_id and ctx.user_id in owners.ids)


@dataclass(frozen=True, slots=True)
class BalanceNotice:
    tenant_id: UUID
    org_id: UUID | None
    credential_id: UUID
    provider: str

    async def deliver(self) -> None:
        try:
            async with tenant_session(SessionTenant(self.tenant_id)) as db:
                owners = await _owners(
                    db,
                    self.tenant_id,
                    self.org_id,
                    self.credential_id,
                    provider=self.provider,
                )
                if not owners or not owners.ids:
                    return
                await notify(
                    db,
                    kind="connection.owner_needed",
                    recipients=owners.ids,
                    tenant_id=self.tenant_id,
                    org_id=owners.org_id,
                    target=Target(TARGET, self.credential_id, owners.name),
                    link=owners.link,
                )
                await db.commit()
        except Exception:
            logger.warning("Could not deliver a model key balance notice")
