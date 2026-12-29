"""Resolve the exact fallback model's credential without forwarding the primary key."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.credential_access import AgentCredentialAccess
from app.agent_runtime.credential_resolution import (
    _company_usable,
    _credential_owned_by_subject,
    needs_moderation_key,
    usable_chat_key,
)
from app.authz.company_catalog import model_scope
from app.credentials.boundary import has_expired
from app.credentials.service import PROVIDER_TO_DEFINITION_KEY
from app.llm_gateway.capabilities import catalog_details
from app.llm_gateway.registry import registered_bindings
from app.models.agent import Agent
from app.models.credential import Credential
from app.models.model import Model
from app.outbound.hosts import host_allowed, host_of


def same_route(provider: str, base_url: str | None, entry: dict[str, Any]) -> bool:
    return provider == entry["provider"] and (base_url or "").rstrip("/") == (
        entry.get("base_url") or ""
    ).rstrip("/")


async def bind_fallback_credentials(
    db: AsyncSession,
    chain: list[dict[str, Any]] | None,
    agent: Agent,
    access: AgentCredentialAccess,
    *,
    record_credential_ids: bool = False,
    selected_as_primary: bool = False,
    redaction: bool = False,
) -> list[dict[str, Any]] | None:
    if not chain:
        return None
    ids = [UUID(str(entry["model_id"])) for entry in chain if entry.get("model_id")]
    models = {
        str(row.id): row
        for row in await db.scalars(
            select(Model).where(
                Model.id.in_(ids), model_scope(access.context.tenant_id), Model.kind == "chat"
            )
        )
    }
    subject = access.subject_context
    bound = []
    for entry in chain:
        target = models.get(str(entry.get("model_id")))
        if target is None or (target.provider, target.base_url, target.model_name) != (
            entry["provider"],
            entry.get("base_url"),
            entry["model_name"],
        ):
            bound.append({**entry, "api_key": None})
            continue
        registered = await registered_bindings(
            db, target, agent, access, backup=True, redaction=redaction
        )
        if registered is not None:
            bound.extend(binding.candidate() for binding in registered)
            continue
        if record_credential_ids:
            entry = {**entry, "catalog": catalog_details(target)}
        if not target.default_credential_id and same_route(
            agent.model.provider, agent.model.base_url, entry
        ):
            bound.append(entry)
            continue
        key = None
        cred = (
            await db.get(Credential, target.default_credential_id)
            if target.default_credential_id
            and access.permits_connection(target.default_credential_id)
            else None
        )
        if (
            cred is not None
            and (redaction or not has_expired(cred))
            and cred.definition_key == PROVIDER_TO_DEFINITION_KEY.get(target.provider)
            and (
                not target.base_url
                or not cred.allowed_hosts
                or host_allowed(host_of(target.base_url), cred.allowed_hosts)
            )
            and (
                _credential_owned_by_subject(cred, subject)
                or await _company_usable(db, cred, agent, access)
            )
        ):
            key = await usable_chat_key(
                cred,
                target,
                direct=selected_as_primary and needs_moderation_key(agent),
                redaction=redaction,
            )
        bound_entry = {**entry, "api_key": key}
        if record_credential_ids and key is not None and cred is not None:
            bound_entry["resolved_credential_id"] = str(cred.id)
            bound_entry["resolved_credential_version"] = cred.updated_at.isoformat()
        bound.append(bound_entry)
    return bound
