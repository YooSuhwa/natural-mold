from dataclasses import dataclass
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.agent_access import agent_object
from app.authz.client import AuthzUnavailable
from app.authz.denials import authz_unavailable, not_found
from app.authz.moldy_scope import unmanaged_agent
from app.authz.org_context import OrganizationActor, OrgContext
from app.authz.org_oversight import load_org_oversight
from app.authz.principal import Principal
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.policy import web_publication
from app.exceptions import AppError
from app.feature_settings import tenant_kind
from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD, Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.organization import Organization, Tenant
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from app.schemas.analytics import Filters, Kind
from app.tenancy.context import tenant_context_from_org
from app.tenancy.limit_usage import company_timezone
from app.tenancy.permissions import tenant_permissions


@dataclass(frozen=True)
class Access:
    ctx: OrgContext
    tenant: Tenant
    kind: Kind
    org_id: UUID | None
    agent_id: UUID | None
    can_edit: bool
    can_tenant: bool
    zone: ZoneInfo
    can_trace: bool = False

    def permits_history_links(self) -> bool:
        if self.kind != "self" or not isinstance(self.tenant.settings, dict):
            return False
        try:
            return not web_publication(self.tenant.settings)
        except GateRejected:
            return False

    @property
    def caller(self) -> UUID | None:
        return self.ctx.user_id if self.kind == "self" else None

    @property
    def scope(self) -> dict:
        return {
            "kind": self.kind,
            "tenant_id": self.ctx.tenant_id,
            "org_id": self.org_id,
            "agent_id": self.agent_id,
            "path": "web_chat",
        }

    def run_actor(self):
        owned = Conversation.user_id == ConversationRun.user_id
        if self.caller:
            return owned & (ConversationRun.user_id == self.caller)
        return owned

    def personal_charges(self):
        if not self.caller:
            raise not_found()
        return (TokenUsage.caller_user_id == self.caller) & or_(
            SpendEvent.settled_at.is_(None), SpendEvent.user_id == self.caller
        )

    def agents(self):
        terms = [
            Agent.tenant_id == self.ctx.tenant_id,
            Agent.runtime_profile == AGENT_RUNTIME_PROFILE_STANDARD,
            unmanaged_agent(),
            Agent.archived_at.is_(None),
            Agent.status == "active",
        ]
        if self.org_id:
            terms.append(Agent.org_id == self.org_id)
        if self.agent_id:
            terms.append(Agent.id == self.agent_id)
        return terms


async def resolve(
    db: AsyncSession,
    ctx: OrgContext,
    authz: AuthzService,
    q: Filters,
    agent: UUID | None,
    user: OrganizationActor,
) -> Access:
    company = await tenant_context_from_org(db, ctx)
    tenant = await db.get_one(Tenant, ctx.tenant_id)
    personal = tenant_kind(tenant.settings) == "personal"
    can_tenant = not personal and "can_view_tenant_usage" in tenant_permissions(company)
    zone = company_timezone(tenant.settings)
    org = q.org_id or ctx.org_id
    if agent is not None and q.scope not in ("org", "tenant"):
        if org != ctx.org_id:
            raise not_found()
        owner = await db.scalar(
            select(Agent.user_id).where(
                Agent.id == agent,
                Agent.org_id == org,
                Agent.tenant_id == ctx.tenant_id,
                Agent.runtime_profile == AGENT_RUNTIME_PROFILE_STANDARD,
                unmanaged_agent(),
                Agent.archived_at.is_(None),
                Agent.status == "active",
            )
        )
        if not owner:
            raise not_found()
        obj = agent_object(agent)
        if authz.enforces("agent"):
            try:
                rights = await authz.batch_check(
                    Principal.for_user(ctx),
                    [("can_run", obj), ("can_edit", obj), ("can_view_config", obj)],
                    consistency="HIGHER_CONSISTENCY",
                )
            except AuthzUnavailable as error:
                raise authz_unavailable() from error
            if not rights.get(("can_run", obj)):
                raise not_found()
            edit = rights.get(("can_edit", obj), False)
            trace = rights.get(("can_view_config", obj), False)
        else:
            if owner != ctx.user_id:
                raise not_found()
            edit = trace = True
        if q.scope == "agent" and not edit:
            raise not_found()
        if personal:
            workspace = await db.get_one(Organization, org)
            name = (workspace.settings or {}).get("timezone")
            try:
                zone = ZoneInfo(name) if isinstance(name, str) and name else ZoneInfo("UTC")
            except (ZoneInfoNotFoundError, ValueError):
                zone = ZoneInfo("UTC")
        return Access(
            ctx,
            tenant,
            q.scope or ("agent" if edit else "self"),
            org,
            agent,
            edit,
            False,
            zone,
            trace,
        )
    if personal or q.scope in ("self", "agent"):
        raise not_found()
    if q.scope == "tenant":
        if q.org_id:
            raise AppError(
                code="invalid_filter",
                message="조직을 선택할 때는 조직 범위를 사용해 주세요.",
                status=422,
            )
        if not can_tenant:
            raise not_found()
        return Access(ctx, tenant, "tenant", None, agent, False, True, zone)
    if org != ctx.org_id and not can_tenant:
        raise not_found()
    if org != ctx.org_id and not await db.scalar(
        select(Organization.id).where(
            Organization.id == org, Organization.tenant_id == ctx.tenant_id
        )
    ):
        raise not_found()
    try:
        workspace = await load_org_oversight(db, user, org, "can_view_usage")
    except AppError as exc:
        if exc.status in (403, 404):
            raise not_found() from exc
        raise
    if workspace.tenant_id != ctx.tenant_id or workspace.status != "active":
        raise not_found()
    return Access(ctx, tenant, "org", org, agent, False, can_tenant, zone)


def same_run_actor(parent: type[ConversationRun]):
    return parent.user_id == ConversationRun.user_id
