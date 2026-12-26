"""Check the exact provider routes and LLM credentials captured by a Rooms actor."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.agent_runtime.credential_access import AgentCredentialAccess
from app.agent_runtime.credential_resolution import (
    _allows_keyless_dev_model,
    _company_usable,
    _credential_owned_by_subject,
    llm_credential_delegated,
)
from app.agent_runtime.fallback_credentials import same_route
from app.agent_runtime.identity import AgentRunSource
from app.agent_runtime.room_actor_policy import RoomModelConnection
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.catalog_fanout import enabled_entries
from app.authz.company_catalog import company_tier, model_scope, stored_policy
from app.authz.conversation_agent_checks import current_authz
from app.authz.org_catalog_queries import CatalogEntry
from app.authz.principal import Principal
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.run_decisions import require_decided
from app.authz.service import Verdict
from app.chat_recovery.identity import recovery_digest
from app.credentials.company_use import designated_to, is_company_credential
from app.credentials.service import PROVIDER_TO_DEFINITION_KEY
from app.error_codes import agent_not_found
from app.llm_gateway.registry import routes_for, target_usable
from app.models.agent import Agent
from app.models.credential import Credential
from app.models.llm_route import LlmRoute
from app.models.model import Model
from app.models.organization import Organization, Tenant
from app.outbound.hosts import host_allowed, host_of

_POLICY_PROJECTION = "room_model_policy"


def _uuid(value: str | None) -> UUID | None:
    return UUID(value) if value else None


def _route(tenant_id: UUID, base_url: str | None, catalog: Mapping[str, Any] | None = None) -> str:
    if catalog and catalog.get("registered_route_id"):
        return recovery_digest(
            tenant_id,
            "room-model-route",
            [
                base_url,
                catalog["registered_route_id"],
                catalog["registered_route_version"],
            ],
        )
    return recovery_digest(tenant_id, "room-model-route", base_url)


def _registration(
    tenant_id: UUID, rows: list[LlmRoute], pin: RoomModelConnection
) -> LlmRoute | None:
    for row in rows:
        if not row.enabled or row.credential_id != pin.credential_id:
            continue
        details = {"registered_route_id": str(row.id), "registered_route_version": row.row_version}
        if _route(tenant_id, row.base_url, details) == pin.route_digest:
            return row
    return None


def room_model_connections(cfg: AgentConfig) -> tuple[RoomModelConnection, ...]:
    if not cfg.model_id:
        raise agent_not_found()
    tenant = cfg.org_context.tenant_id
    primary = RoomModelConnection(
        UUID(cfg.model_id),
        _uuid(cfg.resolved_model_credential_id),
        cfg.provider,
        cfg.model_name,
        _route(tenant, cfg.base_url, cfg.model_catalog),
        cfg.resolved_model_credential_version,
        _uuid(cfg.model_default_credential_id),
        _uuid(cfg.llm_credential_id),
    )
    pins = [primary]
    for entry in cfg.model_fallback_chain or ():
        inherited = "api_key" not in entry and same_route(cfg.provider, cfg.base_url, entry)
        if not inherited and not entry.get("api_key") and not entry.get("resolved_credential_id"):
            continue
        if not entry.get("model_id") or (not inherited and not entry.get("resolved_credential_id")):
            raise agent_not_found()
        credential = primary.credential_id if inherited else UUID(entry["resolved_credential_id"])
        catalog = entry.get("catalog") or {}
        model_default = (
            _uuid(catalog.get("model_default_credential_id"))
            if catalog.get("registered_route_id")
            else None
            if inherited
            else credential
        )
        pins.append(
            RoomModelConnection(
                UUID(str(entry["model_id"])),
                credential,
                entry["provider"],
                entry["model_name"],
                _route(tenant, entry.get("base_url"), catalog),
                primary.credential_version
                if inherited
                else entry.get("resolved_credential_version"),
                model_default,
                inherited=inherited,
            )
        )
    return tuple(pins)


async def require_room_model_catalog(
    db: AsyncSession, access: AgentCredentialAccess, model_ids: Collection[UUID]
) -> dict[UUID, Model]:
    """Require current catalog policy and the credential account's model grant for all IDs."""
    ctx = access.context
    ids = set(model_ids)
    if not ids:
        return {}
    models = {
        m.id: m
        for m in await db.scalars(
            select(Model)
            .options(
                load_only(
                    Model.id,
                    Model.tenant_id,
                    Model.provider,
                    Model.model_name,
                    Model.display_name,
                    Model.kind,
                    Model.base_url,
                    Model.is_visible,
                    Model.default_credential_id,
                    raiseload=True,
                )
            )
            .where(Model.id.in_(ids), model_scope(ctx.tenant_id), Model.kind == "chat")
            .execution_options(populate_existing=True, identity_token=_POLICY_PROJECTION)
        )
    }
    org = await db.get(
        Organization,
        ctx.org_id,
        populate_existing=True,
        identity_token=_POLICY_PROJECTION,
        options=(
            load_only(
                Organization.id, Organization.tenant_id, Organization.settings, raiseload=True
            ),
        ),
    )
    tenant = await db.get(
        Tenant,
        ctx.tenant_id,
        populate_existing=True,
        identity_token=_POLICY_PROJECTION,
        options=(load_only(Tenant.id, Tenant.settings, Tenant.limits, raiseload=True),),
    )
    if tenant is None or org is None or org.tenant_id != tenant.id or models.keys() != ids:
        raise agent_not_found()
    rows = [
        CatalogEntry(
            "model", m.id, m.display_name, "company" if m.tenant_id else "platform", m.is_visible
        )
        for m in models.values()
    ]
    admitted = enabled_entries(rows, company_tier(tenant), stored_policy(org.settings), org.id)
    allowed_root = ctx.root_source if isinstance(ctx, RoomExecutionContext) else AgentRunSource.CHAT
    if len(admitted) != len(ids) or access.identity.source not in {
        allowed_root,
        AgentRunSource.SUBAGENT,
    }:
        raise agent_not_found()
    principal = Principal(
        "user",
        access.identity.credential_subject_user_id,
        org.id,
        run_source="SUBAGENT"
        if access.identity.source == AgentRunSource.SUBAGENT
        else "TRIGGER"
        if allowed_root == AgentRunSource.TRIGGER
        else "CHAT",
    )
    for model_id in ids:
        await require_decided(
            current_authz(),
            principal,
            "can_use",
            f"llm_model:{model_id}",
            min_visible="can_use",
            resource_org_id=org.id,
            legacy=Verdict.ALLOW,
            not_found=agent_not_found(),
        )
    return models


async def recheck_model_connections(
    db: AsyncSession,
    agent: Agent,
    access: AgentCredentialAccess,
    connections: tuple[RoomModelConnection, ...],
) -> None:
    if not connections:
        raise agent_not_found()
    primary = connections[0]
    if primary.model_id != agent.model_id or primary.agent_binding != agent.llm_credential_id:
        raise agent_not_found()
    models = await require_room_model_catalog(db, access, [pin.model_id for pin in connections])
    credentials = {
        c.id: c
        for c in await db.scalars(
            select(Credential)
            .options(
                load_only(
                    Credential.id,
                    Credential.scope,
                    Credential.org_id,
                    Credential.user_id,
                    Credential.tenant_id,
                    Credential.status,
                    Credential.is_system,
                    Credential.definition_key,
                    Credential.updated_at,
                    Credential.allowed_hosts,
                    raiseload=True,
                )
            )
            .where(Credential.id.in_({p.credential_id for p in connections if p.credential_id}))
            .execution_options(populate_existing=True, identity_token=_POLICY_PROJECTION)
        )
    }
    registered = await routes_for(db, access.context.tenant_id, models)
    for i, pin in enumerate(connections):
        model = models[pin.model_id]
        rows = registered.get(model.id, [])
        row = _registration(access.context.tenant_id, rows, pin)
        same_primary = row is not None and model.id == primary.model_id
        if (
            (i and not same_primary and str(model.id) not in (agent.model_fallback_list or []))
            or (model.provider, model.model_name, model.default_credential_id)
            != (pin.provider, pin.model_name, pin.model_default)
            or (
                row is None
                and (
                    (rows and not (i == 0 and primary.agent_binding == pin.credential_id))
                    or _route(access.context.tenant_id, model.base_url) != pin.route_digest
                )
            )
        ):
            raise agent_not_found()
        if pin.credential_id is None and _allows_keyless_dev_model(model):
            continue
        cred = credentials.get(pin.credential_id) if pin.credential_id else None
        if (
            cred is None
            or not access.permits_connection(cred.id)
            or cred.status != "active"
            or cred.updated_at.isoformat() != pin.credential_version
            or cred.definition_key != PROVIDER_TO_DEFINITION_KEY.get(pin.provider)
            or (row is not None and not target_usable(row, cred, model))
            or (cred.allowed_hosts and not _destination_allowed(row or model, cred.allowed_hosts))
        ):
            raise agent_not_found()
        if pin.inherited:
            if pin.credential_id != primary.credential_id or not same_route(
                primary.provider,
                models[primary.model_id].base_url,
                {"provider": model.provider, "base_url": model.base_url},
            ):
                raise agent_not_found()
            continue
        if _credential_owned_by_subject(cred, access.subject_context):
            continue
        if is_company_credential(cred, access.context.tenant_id):
            if await designated_to(db, cred, access.context.org_id) and await _company_usable(
                db, cred, agent, access, authz=current_authz()
            ):
                continue
        elif (
            i == 0
            and primary.agent_binding == cred.id
            and await llm_credential_delegated(cred, agent, access, authz=current_authz())
        ):
            continue
        raise agent_not_found()


def _destination_allowed(model: Model | LlmRoute, allowed_hosts: list[str]) -> bool:
    from app.agent_runtime.model_provider_registry import _OPENAI_FAMILY_BASE_URLS

    default = _OPENAI_FAMILY_BASE_URLS.get(model.provider)
    if model.provider == "anthropic":
        default = "https://api.anthropic.com"
    elif model.provider == "google":
        default = "https://generativelanguage.googleapis.com"
    return host_allowed(host_of(model.base_url or default or ""), allowed_hosts)
