from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agent_api.security import generate_api_key
from app.agent_runtime.identity import AGENT_IDENTITY_FIXED
from app.agent_runtime.runtime_policy import RuntimePolicyV1, resolve_runtime_policy
from app.authz.agent_api_access import require_can_deploy
from app.authz.agent_api_scope import private_api_key_predicate, private_deployment_predicate
from app.authz.agent_execution_scope import AgentExecutionTarget, load_agent_tree_for_execution
from app.authz.moldy_scope import unmanaged_agent
from app.authz.org_context import OrgContext
from app.authz.private_actor import (
    PrivateResourceActor,
    require_private_actor,
    resolve_private_actor,
)
from app.authz.scoping import private_scope_predicate
from app.exceptions import NotFoundError, ValidationError
from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD, Agent
from app.models.agent_api import AgentApiKey, AgentApiKeyDeployment, AgentDeployment
from app.schemas.agent_api import (
    AgentApiKeyCreate,
    AgentApiKeyDeploymentRef,
    AgentDeploymentCandidateResponse,
    AgentDeploymentCreate,
    AgentDeploymentResponse,
    AgentDeploymentUpdate,
)

FIXED_IDENTITY_REASON_CODE = "fixed_identity_required"
_AGENT_MISSING = ("AGENT_NOT_FOUND", "agent not found")
_DEPLOYMENT_MISSING = ("AGENT_DEPLOYMENT_NOT_FOUND", "deployment not found")
_UNAVAILABLE = ("AGENT_API_DEPLOYMENT_NOT_FOUND", "one or more deployments are unavailable")


def utc_now_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _public_runtime_policy(agent: Agent) -> RuntimePolicyV1 | None:
    """Return a typed, canonical portable policy without runtime provenance."""
    resolved = resolve_runtime_policy(agent.runtime_policy)
    return resolved.effective if agent.runtime_policy is not None else None


def expires_at_from_days(days: int | None) -> datetime | None:
    if days is None:
        return None
    return utc_now_naive() + timedelta(days=days)


def deployment_to_response(row: AgentDeployment) -> AgentDeploymentResponse:
    return AgentDeploymentResponse(
        id=row.id,
        agent_id=row.agent_id,
        agent_name=row.agent.name if row.agent is not None else "",
        public_id=row.public_id,
        status=row.status,
        allow_streaming=row.allow_streaming,
        allow_background=row.allow_background,
        rate_limit_per_minute=row.rate_limit_per_minute,
        daily_token_limit=row.daily_token_limit,
        approval_policy="inbox" if row.approval_policy == "inbox" else "blocked",
        runtime_policy=_public_runtime_policy(row.agent),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def serialize_key_deployments(key: AgentApiKey) -> list[AgentApiKeyDeploymentRef]:
    refs: list[AgentApiKeyDeploymentRef] = []
    for link in key.deployment_links:
        deployment = link.deployment
        if deployment is None:
            continue
        refs.append(
            AgentApiKeyDeploymentRef(
                deployment_id=deployment.id,
                agent_id=deployment.agent_id,
                agent_name=deployment.agent.name if deployment.agent is not None else "",
                public_id=deployment.public_id,
                status=deployment.status,
            )
        )
    return refs


def _key_options():
    return (
        selectinload(AgentApiKey.deployment_links)
        .selectinload(AgentApiKeyDeployment.deployment)
        .selectinload(AgentDeployment.agent)
    )


async def list_deployments(db: AsyncSession, context: OrgContext) -> list[AgentDeployment]:
    await require_private_actor(db, context)
    result = await db.execute(
        select(AgentDeployment)
        .where(private_deployment_predicate(context))
        .options(selectinload(AgentDeployment.agent))
        .execution_options(populate_existing=True, autoflush=False)
        .order_by(AgentDeployment.created_at.desc())
    )
    return list(result.scalars().all())


async def list_deployment_candidates(
    db: AsyncSession, context: OrgContext
) -> list[AgentDeploymentCandidateResponse]:
    await require_private_actor(db, context)
    agents_result = await db.execute(
        select(Agent)
        .where(
            private_scope_predicate(Agent, context),
            Agent.runtime_profile == AGENT_RUNTIME_PROFILE_STANDARD,
            unmanaged_agent(),
            Agent.archived_at.is_(None),
        )
        .order_by(Agent.name.asc())
    )
    agents = list(agents_result.scalars().all())
    deployments_result = await db.execute(
        select(AgentDeployment).where(private_deployment_predicate(context))
    )
    deployments_by_agent = {row.agent_id: row for row in deployments_result.scalars().all()}

    candidates: list[AgentDeploymentCandidateResponse] = []
    for agent in agents:
        deployment = deployments_by_agent.get(agent.id)
        eligible = agent.identity_mode == AGENT_IDENTITY_FIXED
        candidates.append(
            AgentDeploymentCandidateResponse(
                agent_id=agent.id,
                agent_name=agent.name,
                runtime_name=agent.runtime_name,
                existing_deployment_id=deployment.id if deployment else None,
                existing_public_id=deployment.public_id if deployment else None,
                eligible=eligible,
                ineligible_reason=None,
                ineligible_reason_code=None if eligible else FIXED_IDENTITY_REASON_CODE,
                runtime_policy=_public_runtime_policy(agent),
            )
        )
    return candidates


async def create_deployment(
    db: AsyncSession, context: OrgContext, data: AgentDeploymentCreate
) -> AgentDeployment:
    await resolve_private_actor(
        db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
    )
    with db.no_autoflush:
        agent_id = await db.scalar(
            select(Agent.id)
            .where(
                Agent.id == data.agent_id,
                private_scope_predicate(Agent, context),
                unmanaged_agent(),
            )
            .execution_options(autoflush=False, populate_existing=True)
        )
    if agent_id is None:
        raise NotFoundError("AGENT_NOT_FOUND", "agent not found")
    await require_can_deploy(context, agent_id, not_found=NotFoundError(*_AGENT_MISSING))
    executable = await load_agent_tree_for_execution(
        db, AgentExecutionTarget(data.agent_id, context)
    )
    agent = next(
        (candidate for candidate in executable.agents if candidate.id == data.agent_id),
        None,
    )
    if agent is None:
        raise NotFoundError("AGENT_NOT_FOUND", "agent not found")
    if agent.identity_mode != AGENT_IDENTITY_FIXED:
        raise ValidationError(
            "AGENT_API_FIXED_IDENTITY_REQUIRED",
            "API deployment requires fixed identity.",
        )

    with db.no_autoflush:
        existing = await db.execute(
            select(AgentDeployment)
            .where(AgentDeployment.agent_id == agent.id, private_deployment_predicate(context))
            .options(selectinload(AgentDeployment.agent))
            .execution_options(autoflush=False, populate_existing=True)
        )
    existing_row = existing.scalar_one_or_none()
    if existing_row is not None:
        return existing_row

    public_id = agent.runtime_name or f"agent_{agent.id.hex[:12]}"
    row = AgentDeployment(
        agent_id=agent.id,
        user_id=context.user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        public_id=public_id,
        allow_streaming=data.allow_streaming,
        allow_background=data.allow_background,
        rate_limit_per_minute=data.rate_limit_per_minute,
        daily_token_limit=data.daily_token_limit,
        approval_policy=data.approval_policy,
    )
    db.add(row)
    await db.commit()
    result = await db.execute(
        select(AgentDeployment)
        .where(AgentDeployment.id == row.id)
        .options(selectinload(AgentDeployment.agent))
    )
    return result.scalar_one()


async def update_deployment(
    db: AsyncSession,
    context: OrgContext,
    deployment_id: uuid.UUID,
    data: AgentDeploymentUpdate,
) -> AgentDeployment:
    await resolve_private_actor(
        db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
    )
    with db.no_autoflush:
        result = await db.execute(
            select(AgentDeployment)
            .where(AgentDeployment.id == deployment_id, private_deployment_predicate(context))
            .options(selectinload(AgentDeployment.agent))
            .execution_options(autoflush=False, populate_existing=True)
        )
    row = result.scalar_one_or_none()
    if row is None:
        raise NotFoundError("AGENT_DEPLOYMENT_NOT_FOUND", "deployment not found")
    await require_can_deploy(context, row.agent_id, not_found=NotFoundError(*_DEPLOYMENT_MISSING))
    if data.status == "active":
        await load_agent_tree_for_execution(db, AgentExecutionTarget(row.agent_id, context))
    if data.status is not None:
        row.status = data.status
    if data.allow_streaming is not None:
        row.allow_streaming = data.allow_streaming
    if data.allow_background is not None:
        row.allow_background = data.allow_background
    if data.rate_limit_per_minute is not None:
        row.rate_limit_per_minute = data.rate_limit_per_minute
    if data.daily_token_limit is not None:
        row.daily_token_limit = data.daily_token_limit
    if data.approval_policy is not None:
        row.approval_policy = data.approval_policy
    await db.commit()
    await db.refresh(row)
    return row


async def _load_deployments_for_key(
    db: AsyncSession, context: OrgContext, deployment_ids: list[uuid.UUID]
) -> list[AgentDeployment]:
    if not deployment_ids:
        return []
    with db.no_autoflush:
        result = await db.execute(
            select(AgentDeployment)
            .where(
                private_deployment_predicate(context),
                AgentDeployment.id.in_(deployment_ids),
            )
            .options(selectinload(AgentDeployment.agent))
            .execution_options(autoflush=False, populate_existing=True)
        )
    rows = list(result.scalars().all())
    if len({row.id for row in rows}) != len(set(deployment_ids)):
        raise ValidationError(
            "AGENT_API_DEPLOYMENT_NOT_FOUND",
            "one or more deployments are unavailable",
        )
    return rows


async def create_api_key(
    db: AsyncSession, context: OrgContext, data: AgentApiKeyCreate
) -> tuple[AgentApiKey, str]:
    await resolve_private_actor(
        db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
    )
    if not data.allow_all_deployments and not data.deployment_ids:
        raise ValidationError(
            "AGENT_API_KEY_DEPLOYMENT_REQUIRED",
            "select at least one deployment or allow all deployments",
        )
    deployments = await _load_deployments_for_key(db, context, data.deployment_ids)
    for deployment in deployments:
        await require_can_deploy(
            context, deployment.agent_id, not_found=ValidationError(*_UNAVAILABLE)
        )
    generated = generate_api_key()
    row = AgentApiKey(
        user_id=context.user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        name=data.name,
        description=data.description,
        key_id=generated.key_id,
        key_hash=generated.secret_hash,
        prefix=generated.prefix,
        last_four=generated.last_four,
        scopes=list(dict.fromkeys(data.scopes)),
        allow_all_deployments=data.allow_all_deployments,
        expires_at=expires_at_from_days(data.expires_in_days),
    )
    for deployment in deployments:
        row.deployment_links.append(AgentApiKeyDeployment(deployment_id=deployment.id))
    db.add(row)
    await db.commit()
    result = await db.execute(
        select(AgentApiKey).where(AgentApiKey.id == row.id).options(_key_options())
    )
    return result.scalar_one(), generated.cleartext


async def list_api_keys(db: AsyncSession, context: OrgContext) -> list[AgentApiKey]:
    await require_private_actor(db, context)
    result = await db.execute(
        select(AgentApiKey)
        .where(private_api_key_predicate(context))
        .options(_key_options())
        .execution_options(populate_existing=True, autoflush=False)
        .order_by(AgentApiKey.created_at.desc())
    )
    return list(result.scalars().all())


async def revoke_api_key(db: AsyncSession, context: OrgContext, key_id: uuid.UUID) -> AgentApiKey:
    await resolve_private_actor(
        db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
    )
    result = await db.execute(
        select(AgentApiKey)
        .where(AgentApiKey.id == key_id, private_api_key_predicate(context))
        .options(_key_options())
        .execution_options(populate_existing=True, autoflush=False)
    )
    row = result.scalar_one_or_none()
    if row is None:
        raise NotFoundError("AGENT_API_KEY_NOT_FOUND", "api key not found")
    if row.revoked_at is None:
        row.revoked_at = utc_now_naive()
        await db.commit()
    result = await db.execute(
        select(AgentApiKey).where(AgentApiKey.id == row.id).options(_key_options())
    )
    return result.scalar_one()
