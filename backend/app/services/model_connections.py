"""Catalog authorization shared by model setup and image dispatch."""

from sqlalchemy import select

from app.authz.company_catalog import company_tier, model_scope, stored_policy
from app.authz.resource_gate import LLM_MODEL, gate_row
from app.authz.runtime import runtime_authz
from app.error_codes import model_not_found
from app.models.model import Model
from app.models.organization import Organization, Tenant


async def connection_model(db, scope, ids, output):
    records = (
        await db.execute(
            select(Model, Tenant, Organization)
            .select_from(Model)
            .join(Tenant, Tenant.id == scope.tenant_id)
            .join(Organization, Organization.tenant_id == Tenant.id)
            .where(
                Model.id.in_(ids),
                model_scope(scope.tenant_id),
                Model.kind == "chat",
                Model.is_visible.is_(True),
                Organization.id == scope.org_id,
                Organization.status == "active",
                Tenant.status == "active",
            )
            .with_for_update(read=True, of=(Model, Tenant, Organization))
            .execution_options(populate_existing=True)
        )
    ).all()
    available = []
    for model, tenant, org in records:
        tier = company_tier(tenant)
        source = "company" if model.tenant_id else "platform"
        if (
            output in (model.output_modalities or ["text"])
            and tier.offers("model", model.id, source, available=True)
            and tier.reaches("model", model.id, source, org.id)
            and stored_policy(org.settings).enabled_for("model", model.id)
        ):
            available.append(model)
    if len(available) != 1:
        raise model_not_found()
    [model] = available

    async def visible():
        return model

    return await gate_row(runtime_authz(), db, scope, LLM_MODEL, model.id, "can_use", visible)
