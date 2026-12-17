"""Status only. Never put finding text, package data or approval notes in notices."""

from sqlalchemy import select

from app.authz.notifications import Target, notify
from app.authz.org_administrators import active_administrators
from app.models.organization import Organization, TenantRoleGrant


async def administrators(db, tenant, org):
    ids = set(
        await db.scalars(select(TenantRoleGrant.user_id).filter_by(tenant_id=tenant, role="admin"))
    )
    organization = await db.get(Organization, org)
    if organization and organization.tenant_id == tenant and organization.status == "active":
        ids.update(await active_administrators(db, organization))
    return ids


async def dispatch(db, tenant, org, owner, key, event, *, admins=False):
    await notify(
        db,
        kind="skill.inspection",
        recipients=[owner],
        tenant_id=tenant,
        org_id=org,
        target=Target("skill_status", key),
        payload={"status": event},
        link="/skills" if event.startswith("platform_") else f"/skills?intake={key}",
    )
    if admins:
        audience = await administrators(db, tenant, org)
        await notify(
            db,
            kind="skill.inspection",
            recipients=audience - {owner},
            tenant_id=tenant,
            org_id=org,
            target=Target("skill_alert", key),
            payload={"status": event},
            link="/skills",
        )


async def status(db, row, event):
    await dispatch(
        db,
        row.tenant_id,
        row.org_id,
        row.user_id,
        row.id,
        event,
        admins=event in ("retry_required", "blocked", "held", "unassigned"),
    )
