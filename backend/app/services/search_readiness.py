from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_mode import available, enroll_new_chat
from app.authz.org_context import OrgContext
from app.config import settings
from app.credentials.company_use import (
    company_credential_usable,
    designated_to,
    is_company_credential,
)
from app.feature_settings import CHAT_EXECUTION_CONTRACT, decide, stored_values
from app.models.agent import Agent
from app.models.organization import Organization, Tenant
from app.models.research_search_usage import ResearchSearchUsage
from app.schemas.search_settings import ProviderState, Readiness
from app.services.orgs.research_search import stored_search_policy
from app.services.search_credentials import SearchPolicyError, resolve_company_key, selection
from app.tenancy.limit_usage import period_of


async def _reason(
    db: AsyncSession, tenant: Tenant, org: Organization, caller: UUID | None
) -> str | None:
    if not settings.research_tavily_enabled:
        return "stopped"
    try:
        config = selection(tenant)
        if not config:
            return "not_configured"
        if not config.credential_id:
            return "company_disabled"
        key = await resolve_company_key(db, tenant, config.credential_id, lock=False)
        if not await designated_to(db, key, org.id):
            return "not_designated"
        if caller and not await company_credential_usable(
            db, key, tenant_id=tenant.id, org_id=org.id, user_id=caller, company_search=True
        ):
            return "unavailable"
        if not config.unit_price or Decimal(config.unit_price.amount) <= 0:
            return "price_required"
    except SearchPolicyError:
        return "unavailable"
    return None


async def readiness(
    db: AsyncSession, org: Organization, *, caller: UUID | None = None
) -> Readiness:
    tenant = await db.get_one(Tenant, org.tenant_id)
    policy = stored_search_policy(org)
    month = period_of(tenant.settings)
    counter = await db.get(ResearchSearchUsage, (tenant.id, org.id, month.start))
    remaining = max(
        0, (policy.monthly_attempt_limit if policy else 0) - (counter.attempts if counter else 0)
    )
    contract = decide(CHAT_EXECUTION_CONTRACT, stored_values(tenant.settings, org.settings))
    states = {}
    for provider in ("tavily", "searxng"):
        reason = None
        if policy is None:
            reason = "policy_required"
        elif provider not in policy.providers:
            reason = "disabled"
        elif not settings.research_company_keys or not available(tenant.id, org.id):
            reason = "stopped"
        elif contract.value is not True:
            reason = "contract_disabled"
        elif not remaining:
            reason = "exhausted"
        elif provider == "tavily":
            reason = await _reason(db, tenant, org, caller)
        states[provider] = ProviderState(ready=reason is None, reason=reason)
    return Readiness(providers=states, remaining=remaining, resets_at=month.resets_at)


async def describe_search_accounts(
    db: AsyncSession, ctx: OrgContext, agent: Agent, items: list[dict[str, Any]]
) -> None:
    """Detail view only. Never return endpoints, key IDs, account names or a run grant."""
    tools = {str(link.tool_id): link.tool for link in agent.tool_links}
    providers: dict[str, bool] | None = None
    for item in items:
        if (
            item.get("agent_id") != str(agent.id)
            or item["kind"] != "tool"
            or item["result"] in ("no_permission", "unavailable")
        ):
            continue
        tool = tools.get(item.get("id", ""))
        if not tool:
            continue
        key = tool.definition_key
        if key in ("research_search", "tavily_search"):
            if providers is None:
                providers = {"tavily": False, "searxng": False}
                org = await db.get_one(Organization, ctx.org_id)
                if (
                    org.tenant_id == ctx.tenant_id
                    and org.status == "active"
                    and await enroll_new_chat(db, ctx)
                ):
                    try:
                        state = await readiness(db, org, caller=ctx.user_id)
                    except ValidationError:
                        pass
                    else:
                        providers = {name: value.ready for name, value in state.providers.items()}
            item["search_accounts"] = (
                providers if key == "research_search" else {"tavily": providers["tavily"]}
            )
        elif key and key.startswith(("google_search_", "naver_search_")):
            if tool.credential_mode == "per_user":
                account = "owner" if agent.identity_mode == "fixed" else "caller"
            elif tool.credential is None:
                continue
            elif is_company_credential(tool.credential, ctx.tenant_id):
                account = "company"
            elif tool.credential.is_system:
                account = "operator"
            else:
                account = "owner"
            item["search_accounts"] = {account: item["result"] == "ready"}
