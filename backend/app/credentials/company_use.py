"""Company shared credentials (``scope='tenant'``) reaching a run's organization.

A company credential is usable by a user acting in an organization the company designated
it to (``tenants.settings.credential_orgs``). Legacy and shadow modes answer from that
designation; enforced mode asks OpenFGA ``credential#can_use`` for the *user* principal
(the designation fans out as ``organization#member`` consumers, and an agent principal is
never an organization member).
"""

from __future__ import annotations

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.company_catalog import CREDENTIAL_ORGS_KEY, designations
from app.authz.error_codes import authorization_error
from app.authz.principal import Principal, RunSource
from app.authz.run_decisions import require_decided
from app.authz.runtime import runtime_authz
from app.authz.service import AuthzService
from app.authz.service_types import Verdict
from app.exceptions import AppError
from app.models.credential import Credential
from app.models.organization import Tenant


def is_company_credential(credential: Credential, tenant_id: UUID) -> bool:
    return (
        credential.scope == "tenant"
        and credential.tenant_id == tenant_id
        and credential.org_id is None
        and credential.user_id is None
    )


async def designated_to(db: AsyncSession, credential: Credential, org_id: UUID) -> bool:
    settings = await db.scalar(select(Tenant.settings).where(Tenant.id == credential.tenant_id))
    return org_id in designations(settings, CREDENTIAL_ORGS_KEY).get(credential.id, ())


async def company_credential_usable(
    db: AsyncSession,
    credential: Credential,
    *,
    user_id: UUID,
    org_id: UUID,
    tenant_id: UUID,
    run_source: RunSource = "CHAT",
    company_search: bool = False,
    statuses: Collection[str] = ("active",),
    authz: AuthzService | None = None,
) -> bool:
    if credential.definition_key == "tavily" and not company_search:
        return False
    if not is_company_credential(credential, tenant_id) or credential.status not in statuses:
        return False
    reaches = await designated_to(db, credential, org_id)
    try:
        await require_decided(
            authz or runtime_authz(),
            Principal("user", user_id, org_id, run_source=run_source),
            "can_use",
            f"credential:{credential.id}",
            min_visible="can_use",
            resource_org_id=org_id,
            legacy=Verdict.ALLOW if reaches else Verdict.NOT_FOUND,
            not_found=authorization_error("not_found"),
        )
    except AppError as denied:
        if denied.status in (403, 404):
            return False
        raise
    return True


async def usable_company_credentials(
    db: AsyncSession, *, user_id: UUID, org_id: UUID, tenant_id: UUID
) -> list[Credential]:
    """Every active company credential ``user_id`` may use in ``org_id``, newest first."""
    rows = await db.scalars(
        select(Credential)
        .where(
            Credential.scope == "tenant",
            Credential.tenant_id == tenant_id,
            Credential.org_id.is_(None),
            Credential.status == "active",
        )
        .order_by(Credential.created_at.desc(), Credential.id)
    )
    return [
        row
        for row in rows
        if await company_credential_usable(
            db, row, user_id=user_id, org_id=org_id, tenant_id=tenant_id
        )
    ]


async def company_credentials_for(
    db: AsyncSession, tenant_id: UUID, definition_key: str
) -> list[Credential]:
    """Active company credentials of one type, newest first (callers check the reach)."""
    rows = await db.scalars(
        select(Credential)
        .where(
            Credential.scope == "tenant",
            Credential.tenant_id == tenant_id,
            Credential.org_id.is_(None),
            Credential.definition_key == definition_key,
            Credential.status == "active",
        )
        .order_by(Credential.created_at.desc(), Credential.id)
    )
    return list(rows)
