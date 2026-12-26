"""Account availability for the company register, without projecting private account data."""

from collections.abc import Collection
from datetime import UTC, date, datetime
from enum import IntEnum
from uuid import UUID

from sqlalchemy import ColumnElement, and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.agent_runtime.identity import AGENT_IDENTITY_PER_USER
from app.authz.credential_binding_scope import selected_binding
from app.authz.private_actor import private_actor_current_rows
from app.authz.scoping import RequiredPrivateScopedModel
from app.credentials.service import OAUTH_DEFINITIONS
from app.models.agent import Agent
from app.models.authz import ResourceGrant as Grant
from app.models.connection_profile import ConnectionProfile as Profile
from app.models.credential import Credential
from app.models.mcp_tool import McpTool
from app.models.organization import OrganizationMember
from app.models.organization_group import GroupMember
from app.models.resource_credential_binding import ResourceCredentialBinding as Binding


class Selection(IntEnum):
    CHOOSE = 0
    SIGN_IN = 1
    EXPIRED = 2
    ACTIVE = 3


def expired_key(today: date) -> ColumnElement[bool]:
    return and_(
        Credential.expires_on.is_not(None),
        Credential.expires_on < today,
        Credential.definition_key.not_in(OAUTH_DEFINITIONS),
    )


def _principal(model: type[RequiredPrivateScopedModel]) -> ColumnElement[bool]:
    groups = (
        select(GroupMember.group_id)
        .where(
            GroupMember.org_id == model.org_id,
            GroupMember.tenant_id == model.tenant_id,
            GroupMember.user_id == model.user_id,
        )
        .correlate_except(GroupMember)
    )
    return or_(
        and_(Grant.principal_type == "user", Grant.principal_id == model.user_id),
        and_(Grant.principal_type == "group", Grant.principal_id.in_(groups)),
        and_(Grant.principal_type == "organization", Grant.principal_id == model.org_id),
    )


def _subject(
    model: type[RequiredPrivateScopedModel], *, caller: bool = False
) -> ColumnElement[bool]:
    """Agent owners and current sharing candidates. This report confers no runtime access."""
    shared = (
        select(Grant.id)
        .where(
            Grant.tenant_id == Agent.tenant_id,
            Grant.org_id == Agent.org_id,
            Grant.resource_type == "agent",
            Grant.resource_id == Agent.id,
            Grant.state == "active",
            Grant.relation.in_(("consumer", "viewer", "editor", "manager")),
            or_(Grant.expires_at.is_(None), Grant.expires_at > datetime.now(UTC)),
            _principal(model),
        )
        .correlate_except(Grant)
        .exists()
    )
    return and_(
        model.org_id == Agent.org_id,
        model.tenant_id == Agent.tenant_id,
        or_(
            model.user_id == Agent.user_id,
            shared if caller else and_(Agent.identity_mode == AGENT_IDENTITY_PER_USER, shared),
        ),
        private_actor_current_rows(model),
    )


def mcp_caller_available() -> ColumnElement[bool]:
    """MCP blocks follow the actual caller, even if a fixed agent uses the owner's account."""
    member = aliased(OrganizationMember)
    blocked = (
        select(Grant.id)
        .where(
            Grant.tenant_id == Agent.tenant_id,
            Grant.org_id == Agent.org_id,
            Grant.resource_type == "mcp_tool",
            Grant.resource_id == McpTool.id,
            Grant.relation == "blocked",
            Grant.state == "active",
            _principal(member),
        )
        .correlate_except(Grant)
        .exists()
    )
    return (
        select(member.user_id)
        .where(_subject(member, caller=True), ~blocked)
        .correlate_except(member)
        .exists()
    )


async def local_selections(
    db: AsyncSession,
    tenant: UUID,
    agents: Collection[UUID],
    resources: Collection[UUID],
    *,
    today: date,
) -> dict[tuple[UUID, str, UUID, str], Selection]:
    if not resources:
        return {}
    state = case(
        (expired_key(today), Selection.EXPIRED.value),
        (
            and_(
                Credential.status == "active",
                or_(Binding.profile_id.is_(None), Profile.status == "active"),
            ),
            Selection.ACTIVE.value,
        ),
        (Credential.status.in_(("auth_needed", "expired")), Selection.SIGN_IN.value),
        (Profile.status == "auth_needed", Selection.SIGN_IN.value),
        else_=Selection.CHOOSE.value,
    )
    rows = await db.execute(
        select(
            Agent.id,
            Binding.resource_type,
            Binding.resource_id,
            Credential.definition_key,
            func.max(state),
        )
        .select_from(Agent)
        .join(Binding, _subject(Binding))
        .join(
            Credential,
            and_(
                Credential.id == Binding.credential_id,
                Credential.tenant_id == Binding.tenant_id,
                Credential.org_id == Binding.org_id,
                Credential.is_system.is_(False),
            ),
        )
        .outerjoin(Profile, Profile.id == Binding.profile_id)
        .where(
            Agent.tenant_id == tenant,
            Agent.id.in_(agents),
            Binding.resource_id.in_(resources),
            selected_binding(),
        )
        .group_by(Agent.id, Binding.resource_type, Binding.resource_id, Credential.definition_key)
    )
    return {
        (agent, kind, key, definition): Selection(status)
        for agent, kind, key, definition, status in rows
    }


async def provider_selections(
    db: AsyncSession, tenant: UUID, agents: Collection[UUID], providers: Collection[str]
) -> dict[tuple[UUID, str, str], Selection]:
    if not providers:
        return {}
    state = case(
        (Profile.is_default.is_(False), Selection.CHOOSE.value),
        (Profile.status == "active", Selection.ACTIVE.value),
        else_=Selection.SIGN_IN.value,
    )
    rows = await db.execute(
        select(Agent.id, Profile.provider_key, Profile.definition_key, func.max(state))
        .select_from(Agent)
        .join(Profile, _subject(Profile))
        .where(
            Agent.tenant_id == tenant,
            Agent.id.in_(agents),
            Profile.provider_key.in_(providers),
            Profile.status.in_(("active", "auth_needed")),
        )
        .group_by(Agent.id, Profile.provider_key, Profile.definition_key)
    )
    return {(agent, provider, app): Selection(status) for agent, provider, app, status in rows}
