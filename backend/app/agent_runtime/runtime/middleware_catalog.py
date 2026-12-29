"""Price a named middleware model only on its authorized provider endpoint."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from app.agent_runtime.fallback_credentials import same_route
from app.authz.catalog_fanout import enabled_entries
from app.authz.company_catalog import company_tier, model_scope, stored_policy
from app.authz.org_catalog_queries import CatalogEntry
from app.database import tenant_session
from app.guardrails.events import parse_uuid
from app.llm_gateway.capabilities import catalog_details
from app.llm_gateway.key_reference import gateway_address
from app.models.model import Model
from app.models.organization import Organization, Tenant

if TYPE_CHECKING:
    from app.agent_runtime.runtime_config import AgentConfig

MODEL_FIELDS = frozenset({"model", "fallback_model"})


def has_middleware_reference(cfg: AgentConfig, provider: str) -> bool:
    """Use the already authorized primary credential only at its official address."""
    return (
        provider == cfg.provider
        and parse_uuid(cfg.resolved_model_credential_id or cfg.llm_credential_id) is not None
        and gateway_address(provider, cfg.base_url)
    )


async def middleware_catalog(
    cfg: AgentConfig, configs: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Only attach rates and model IDs. The owner still supplies the credential and URL."""
    from app.agent_runtime.middleware_registry import never_runs

    names = {
        value.split(":", 1)[1]
        for item in configs
        if not never_runs(str(item.get("type")))
        for field in MODEL_FIELDS
        if isinstance(value := (item.get("params") or {}).get(field), str)
        and value.startswith(f"{cfg.provider}:")
        and value != f"{cfg.provider}:{cfg.model_name}"
    }
    key = (cfg.provider_api_keys or {}).get(cfg.provider)
    if not names or key is None or (not key and not has_middleware_reference(cfg, cfg.provider)):
        return {}
    ctx = cfg.org_context
    async with tenant_session(ctx) as db:
        candidates = list(
            await db.scalars(
                select(Model).where(
                    model_scope(ctx.tenant_id),
                    Model.kind == "chat",
                    Model.provider == cfg.provider,
                    Model.model_name.in_(names),
                    Model.is_visible.is_(True),
                )
            )
        )
        if not candidates:
            return {}
        tenant = await db.get(Tenant, ctx.tenant_id)
        org = await db.get(Organization, ctx.org_id)
        if not tenant or not org or org.tenant_id != tenant.id:
            return {}
        listed = [
            CatalogEntry("model", m.id, m.display_name, "company" if m.tenant_id else "platform")
            for m in candidates
            if same_route(
                cfg.provider, cfg.base_url, {"provider": m.provider, "base_url": m.base_url}
            )
        ]
        visible = enabled_entries(listed, company_tier(tenant), stored_policy(org.settings), org.id)
        ids = {row.id for row in visible}
        grouped: dict[str, list[Model]] = defaultdict(list)
        for model in candidates:
            if model.id in ids:
                grouped[f"{model.provider}:{model.model_name}"].append(model)
        return {
            name: {"model_id": str(rows[0].id), "catalog": catalog_details(rows[0])}
            for name, rows in grouped.items()
            if len(rows) == 1
        }
