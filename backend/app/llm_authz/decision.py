"""Check one send against the database and open its key.

The worker chose the model and the connection. This asks only what may have changed since: the
attempt is unsent, the run and actor may continue, and the company allows the model and key.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.model_provider_registry import PROVIDER_API_KEY_MAP
from app.authz.approval_scope import active_agent_stop
from app.authz.catalog_fanout import enabled_entries
from app.authz.company_catalog import company_tier, model_scope, stored_policy
from app.authz.org_catalog_queries import CatalogEntry
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.credentials.boundary import has_expired, open_values
from app.credentials.service import PROVIDER_TO_DEFINITION_KEY, find_system_by_definition
from app.database import tenant_session
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.emergency_stop import EmergencyStop
from app.models.execution_contract import Attempt, ExecutionRequest, Participant
from app.models.model import Model
from app.models.organization import Organization, Tenant
from app.models.system_llm_setting import SystemLlmSetting
from app.outbound.hosts import host_allowed

from .contract import HOSTS, Refusal, Refused
from .tokens import Grant


@dataclass(frozen=True, slots=True)
class _Owner:
    tenant_id: UUID
    org_id: UUID | None
    user_id: UUID | None = None


async def open_key(grant: Grant, *, maker: Callable[[], AsyncSession] | None = None) -> str:
    """The provider key of this send. Asking twice with one token is refused."""
    sessions: Any = maker
    owner = _Owner(grant.tenant_id, grant.org_id)
    async with tenant_session(owner, maker=sessions) as db:
        model_id = await _use_attempt(db, grant)
        tenant = await _company(db, grant)
        model = await _model(db, grant, tenant, model_id)
        key = await _key(db, grant, tenant, model)
        await db.commit()
    return key


async def _use_attempt(db: AsyncSession, grant: Grant) -> UUID | None:
    used = await db.execute(
        update(Attempt)
        .where(
            Attempt.attempt_id == grant.attempt_id,
            Attempt.tenant_id == grant.tenant_id,
            Attempt.org_id.is_(None) if grant.org_id is None else Attempt.org_id == grant.org_id,
            Attempt.transport == "agentgateway",
            Attempt.token_used_at.is_(None),
            Attempt.ended_at.is_(None),
        )
        .values(token_used_at=datetime.now(UTC))
        .returning(Attempt.request_id, Attempt.path_id, Attempt.participant_id, Attempt.model_id)
        .execution_options(synchronize_session=False)
    )
    row = used.one_or_none()
    if row is None:
        raise Refused(Refusal.TOKEN_USED)
    source = await db.execute(
        select(
            ExecutionRequest.source_kind,
            ExecutionRequest.source_id,
            ExecutionRequest.caller_user_id,
            ExecutionRequest.target_id,
            Participant.actor_agent_id,
        )
        .join(Participant, Participant.request_id == ExecutionRequest.request_id)
        .where(
            ExecutionRequest.request_id == row.request_id,
            ExecutionRequest.tenant_id == grant.tenant_id,
            ExecutionRequest.org_id == grant.org_id,
            Participant.participant_id == row.participant_id,
            Participant.path_id == row.path_id,
            Participant.tenant_id == grant.tenant_id,
            Participant.org_id == grant.org_id,
            Participant.caller_user_id.is_not_distinct_from(ExecutionRequest.caller_user_id),
            Participant.run_source == ExecutionRequest.source_kind,
        )
    )
    subject = source.one_or_none()
    if subject is None:
        raise Refused(Refusal.RUN_ENDED)
    actor = subject.actor_agent_id
    if actor is not None:
        if actor != subject.target_id:
            raise Refused(Refusal.RUN_ENDED)
        await _active_actor(
            db,
            grant,
            actor,
            subject.caller_user_id,
            subject.source_id if subject.source_kind == "llm_run" else None,
        )
    elif subject.source_kind == "llm_run":
        raise Refused(Refusal.RUN_ENDED)
    return row.model_id


async def _active_actor(
    db: AsyncSession, grant: Grant, actor: UUID, caller: UUID | None, run: str | None
) -> None:
    """Only a send inside a run requires it to be running. Its caller may share the agent."""
    stopped = select(EmergencyStop.id).where(
        active_agent_stop(grant.tenant_id, Agent.id, Agent.user_id)
    )
    allowed = select(Agent.id).where(
        Agent.id == actor,
        Agent.tenant_id == grant.tenant_id,
        Agent.archived_at.is_(None),
        ~stopped.exists(),
    )
    if grant.org_id is not None:
        allowed = allowed.where(Agent.org_id == grant.org_id)
    if run is not None:
        if grant.org_id is None or caller is None:
            raise Refused(Refusal.RUN_ENDED)
        try:
            run_id = UUID(run)
        except ValueError as error:
            raise Refused(Refusal.RUN_ENDED) from error
        ctx = OrgContext(tenant_id=grant.tenant_id, org_id=grant.org_id, user_id=caller)
        allowed = allowed.join(ConversationRun, ConversationRun.agent_id == Agent.id).where(
            private_scope_predicate(ConversationRun, ctx),
            ConversationRun.id == run_id,
            ConversationRun.status == "running",
            ConversationRun.cancel_requested_at.is_(None),
        )
    if await db.scalar(allowed) is None:
        raise Refused(Refusal.RUN_ENDED)


async def _company(db: AsyncSession, grant: Grant) -> Tenant:
    tenant = await db.get(Tenant, grant.tenant_id)
    if tenant is None or tenant.status != "active":
        raise Refused(Refusal.COMPANY)
    return tenant


async def _model(
    db: AsyncSession, grant: Grant, tenant: Tenant, model_id: UUID | None
) -> Model | None:
    """A model that a setting names by text has no row, and only its key is checked."""
    if model_id is None:
        return None
    model = await db.scalar(select(Model).where(Model.id == model_id, model_scope(grant.tenant_id)))
    if model is None or (model.provider, model.model_name) != (grant.provider, grant.model_name):
        raise Refused(Refusal.MODEL)
    source = "company" if model.tenant_id else "platform"
    entry = CatalogEntry("model", model.id, model.display_name, source, model.is_visible)
    tier = company_tier(tenant)
    if grant.org_id is None:
        allowed = tier.offers(entry.kind, entry.id, entry.source, available=entry.available)
    else:
        org = await db.get(Organization, grant.org_id)
        allowed = (
            org is not None
            and org.tenant_id == tenant.id
            and bool(enabled_entries([entry], tier, stored_policy(org.settings), org.id))
        )
    if not allowed:
        raise Refused(Refusal.MODEL)
    return model


async def _key(db: AsyncSession, grant: Grant, tenant: Tenant, model: Model | None) -> str:
    definition = PROVIDER_TO_DEFINITION_KEY[grant.provider]
    if grant.credential_id is None:
        if not company_tier(tenant).allow_system_models:
            raise Refused(Refusal.CREDENTIAL)
        if key := PROVIDER_API_KEY_MAP.get(grant.provider):
            return key
        credential = await find_system_by_definition(db, definition)
    else:
        credential = await db.get(Credential, grant.credential_id)
    if (
        credential is None
        or credential.status != "active"
        or has_expired(credential)
        or credential.definition_key != definition
        or not await _reaches(db, credential, grant, tenant, model)
        or (
            credential.allowed_hosts
            and not host_allowed(HOSTS[grant.provider], credential.allowed_hosts)
        )
    ):
        raise Refused(Refusal.CREDENTIAL)
    values = await open_values(credential, "run")
    key = values.get("api_key") or values.get("token")
    if not key:
        raise Refused(Refusal.CREDENTIAL)
    return str(key)


async def _reaches(
    db: AsyncSession, credential: Credential, grant: Grant, tenant: Tenant, model: Model | None
) -> bool:
    if credential.tenant_id is None:
        return (
            credential.is_system
            and credential.scope != "tenant"
            and credential.org_id is None
            and company_tier(tenant).allow_system_models
        )
    if credential.tenant_id != tenant.id:
        return False
    if credential.scope != "tenant":
        return credential.org_id == grant.org_id
    if grant.org_id is None or company_tier(tenant).credential_reaches(credential.id, grant.org_id):
        return True
    if model is not None and model.default_credential_id == credential.id:
        return True
    named = select(SystemLlmSetting.id).where(
        SystemLlmSetting.tenant_id == tenant.id, SystemLlmSetting.credential_id == credential.id
    )
    return await db.scalar(named.limit(1)) is not None
