from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_mode import available
from app.config import settings
from app.credentials.company_use import designated_to
from app.models.organization import Organization, Tenant
from app.models.research_search_usage import ResearchSearchUsage
from app.schemas.search_settings import ProviderState, Readiness
from app.services.orgs.research_search import research_search_policy_view
from app.services.search_credentials import SearchPolicyError, resolve_company_key, selection
from app.tenancy.limit_usage import period_of


async def _reason(db: AsyncSession, tenant: Tenant, org: Organization) -> str | None:
    if not settings.research_tavily_enabled:
        return "stopped"
    try:
        config = selection(tenant)
        if not config or not config.credential_id:
            return "not_configured"
        key = await resolve_company_key(db, tenant, config.credential_id, lock=False)
        if not await designated_to(db, key, org.id):
            return "not_designated"
        if not config.unit_price or Decimal(config.unit_price.amount) <= 0:
            return "price_required"
    except SearchPolicyError:
        return "unavailable"
    return None


async def readiness(db: AsyncSession, org: Organization) -> Readiness:
    tenant = await db.get_one(Tenant, org.tenant_id)
    policy = research_search_policy_view(org).policy
    month = period_of(tenant.settings)
    counter = await db.get(ResearchSearchUsage, (tenant.id, org.id, month.start))
    remaining = max(
        0, (policy.monthly_attempt_limit if policy else 0) - (counter.attempts if counter else 0)
    )
    states = {}
    for provider in ("tavily", "searxng"):
        reason = None
        if not policy or provider not in policy.providers:
            reason = "disabled"
        elif not settings.research_company_keys or not available(tenant.id, org.id):
            reason = "stopped"
        elif not remaining:
            reason = "exhausted"
        elif provider == "tavily":
            reason = await _reason(db, tenant, org)
        states[provider] = ProviderState(ready=reason is None, reason=reason)
    return Readiness(providers=states, remaining=remaining, resets_at=month.resets_at)
