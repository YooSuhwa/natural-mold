from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.agent_runtime.run_secrets import add_run_secrets
from app.authz.company_catalog import allows_system_models, company_tier, stored_policy
from app.authz.org_context import OrgContext
from app.config import settings
from app.exceptions import AppError
from app.models.credential import Credential
from app.models.model import Model
from app.models.organization import Organization, Tenant
from app.models.system_llm_setting import SystemLlmSetting
from app.outbound.destination import CredentialDestination, OutboundBlockedError, check_destination
from app.services import system_credential_resolver
from app.services.execution_contract.identity import digest
from app.services.skill_evaluation_usage import ModelPricing

from . import evaluation_gateway, evaluation_send

LIMITS = {"agent": (49152, 2048), "grade": (16384, 1024)}
ROLES = ("text_primary", "text_fallback")


def _unavailable() -> AppError:
    return AppError(
        "pricing_unavailable", "평가 모델의 연결 설정과 단가, 호출 한도를 확인해 주세요.", 409
    )


def _changed() -> AppError:
    return AppError("evaluation_changed", "평가 조건이 바뀌었어요. 견적을 다시 확인해 주세요.", 409)


async def _scope(db: AsyncSession, ctx: OrgContext) -> tuple[Tenant, Organization]:
    row = (
        await db.execute(
            select(Tenant, Organization)
            .options(
                load_only(Tenant.id, Tenant.limits, Tenant.settings),
                load_only(Organization.id, Organization.settings),
            )
            .join_from(Tenant, Organization, Organization.tenant_id == Tenant.id)
            .where(
                Tenant.id == ctx.tenant_id,
                Tenant.status == "active",
                Organization.id == ctx.org_id,
                Organization.status == "active",
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if not row:
        raise _unavailable()
    return row[0], row[1]


async def _setting(db: AsyncSession, tenant: Tenant, role: str) -> SystemLlmSetting:
    async def load(tenant_id: UUID | None) -> SystemLlmSetting | None:
        return await db.scalar(
            select(SystemLlmSetting)
            .filter_by(tenant_id=tenant_id, role=role)
            .execution_options(populate_existing=True)
        )

    selected = await load(tenant.id)
    if not selected or (selected.credential_id is None and not selected.model_name):
        if not allows_system_models(tenant):
            raise _unavailable()
        selected = await load(None)
    if not selected or not selected.credential_id or not (selected.model_name or "").strip():
        raise _unavailable()
    return selected


async def _credential(
    db: AsyncSession, tenant: Tenant, selected: SystemLlmSetting, *, availability: bool
) -> Credential:
    company = (Credential.scope == "tenant") & (Credential.tenant_id == tenant.id)
    platform = (Credential.scope == "platform") & Credential.tenant_id.is_(None)
    scope = company if selected.tenant_id is not None else platform
    if selected.tenant_id is not None and allows_system_models(tenant):
        scope = company | platform
    query = select(Credential).where(
        scope,
        Credential.id == selected.credential_id,
        Credential.user_id.is_(None),
        Credential.org_id.is_(None),
        Credential.is_system.is_(True),
        Credential.status == "active",
    )
    if availability:
        query = query.options(
            load_only(
                Credential.id,
                Credential.tenant_id,
                Credential.definition_key,
                Credential.updated_at,
                Credential.field_keys,
                Credential.allowed_hosts,
                raiseload=True,
            )
        )
    row = await db.scalar(query.execution_options(populate_existing=True))
    if not row or (row.field_keys and not {"api_key", "token"}.intersection(row.field_keys)):
        raise _unavailable()
    return row


async def _registered_model(
    db: AsyncSession,
    tenant: Tenant,
    org: Organization,
    credential: Credential,
    selected: SystemLlmSetting,
) -> Model:
    query = select(Model).where(
        Model.provider == credential.definition_key,
        Model.model_name == selected.model_name,
        Model.kind == "chat",
    )
    scopes = [None] if credential.tenant_id is None else [tenant.id, None]
    for tenant_id in scopes:
        models = (
            await db.scalars(
                query.filter_by(tenant_id=tenant_id)
                .limit(2)
                .execution_options(populate_existing=True)
            )
        ).all()
        if models:
            break
    if len(models) != 1:
        raise _unavailable()
    model = models[0]
    try:
        tier = company_tier(tenant)
        org_policy = stored_policy(org.settings)
    except ValueError:
        raise _unavailable() from None
    source = "company" if model.tenant_id else "platform"
    if (
        not model.is_visible
        or not tier.policy.enabled_for("model", model.id)
        or not tier.reaches("model", model.id, source, org.id)
        or not org_policy.enabled_for("model", model.id)
        or (
            credential.id in tier.credential_orgs
            and not tier.credential_reaches(credential.id, org.id)
        )
    ):
        raise _unavailable()
    return model


def _endpoint(provider: str, url: str | None) -> str:
    if provider == "openai_compatible":
        return evaluation_gateway.endpoint(url)
    expected = evaluation_send.DIRECT.get(provider)
    if not expected:
        raise _unavailable()
    actual = url.removesuffix("/") if url else expected
    if actual != expected and not (provider == "anthropic" and actual == expected + "/v1"):
        raise _unavailable()
    return expected


def _limits(model: Model, purpose: str) -> tuple[int, int]:
    if purpose == "agent" and model.supports_function_calling is not True:
        raise AppError(
            "agent_tools_unsupported", "도구 호출을 지원하는 실행 모델을 선택해 주세요.", 409
        )
    if (
        model.model_name.lower().split("/")[-1].startswith(("o1", "o3", "o4", "gpt-5"))
        or (model.input_modalities is not None and "text" not in model.input_modalities)
        or (model.output_modalities is not None and "text" not in model.output_modalities)
    ):
        raise _unavailable()
    incoming, outgoing = LIMITS[purpose]
    if model.max_output_tokens is not None:
        outgoing = min(outgoing, model.max_output_tokens)
    if model.context_window is not None:
        incoming = min(incoming, model.context_window - outgoing)
    if min(incoming, outgoing) <= 0:
        raise _unavailable()
    return incoming, outgoing


def call_ceiling(provider: str, purpose: str, price: ModelPricing) -> Decimal:
    if any(
        value is None
        or not value.is_finite()
        or not 0 < value < Decimal("10000")
        or value.quantize(Decimal("1e-8")) != value
        for value in (price.cost_per_input_token, price.cost_per_output_token)
    ):
        raise _unavailable()
    if provider != "openai" and price.cost_per_cache_read_token is not None:
        raise _unavailable()
    cost = price.maximum(*LIMITS[purpose])
    if cost is None or cost <= 0:
        raise _unavailable()
    if provider in evaluation_send.DIRECT:
        return cost
    if provider != "openai_compatible":
        raise _unavailable()
    ceiling = settings.skill_evaluation_litellm_call_max_usd
    if purpose == "agent" and settings.skill_agent_evaluation_litellm_call_max_usd is not None:
        ceiling = settings.skill_agent_evaluation_litellm_call_max_usd
    if (
        ceiling is None
        or not ceiling.is_finite()
        or ceiling < cost
        or ceiling >= Decimal("10000")
        or ceiling.quantize(Decimal("1e-8")) != ceiling
    ):
        raise _unavailable()
    return ceiling


@dataclass(frozen=True, slots=True)
class _Connection:
    setting: SystemLlmSetting
    credential: Credential
    model: Model
    url: str

    def plan(self, purpose: str) -> dict:
        incoming, outgoing = _limits(self.model, purpose)
        read = self.model.cost_per_cache_read_token if self.model.provider == "openai" else None
        pricing = ModelPricing(
            self.model.cost_per_input_token, self.model.cost_per_output_token, read
        )
        unit = call_ceiling(self.model.provider, purpose, pricing)
        rate_in = format(self.model.cost_per_input_token, "f")
        rate_out = format(self.model.cost_per_output_token, "f")
        amount = format(unit, ".8f")
        rates = [str(self.model.id), rate_in, rate_out, amount, purpose]
        cache = {}
        if read is not None:
            cache["cost_per_cache_read_token"] = format(read, "f")
            rates.append(cache["cost_per_cache_read_token"])
        return {
            "purpose": purpose,
            "role": self.setting.role,
            "provider": self.model.provider,
            "model_name": self.model.model_name,
            "base_url": self.url,
            "transport": "direct",
            "credential_id": str(self.credential.id),
            "connection_revision": self.credential.connection_revision,
            "setting_id": str(self.setting.id),
            "setting_revision": self.setting.updated_at.isoformat(),
            "price_version": digest(rates),
            **cache,
            "cost_per_input_token": rate_in,
            "cost_per_output_token": rate_out,
            "unit_usd": amount,
            "input_limit": incoming,
            "output_limit": outgoing,
        }

    def saved(self, tenant: Tenant) -> evaluation_send.SavedKey:
        """A platform model is named only where the authorization server would allow it."""
        named = self.model.tenant_id is not None or allows_system_models(tenant)
        return evaluation_send.SavedKey(self.credential.id, self.model.id if named else None)

    async def key(self, db: AsyncSession, tenant: Tenant, *, direct: bool) -> str:
        """An empty key stays with the authorization server, which opens it for the send."""
        try:
            key, url = await system_credential_resolver.open_model_key(
                db,
                credential_id=self.credential.id,
                provider=self.model.provider,
                tenant=tenant,
                direct=direct,
            )
        except SQLAlchemyError:
            raise
        except Exception:
            raise _unavailable() from None
        if key is None or key.isspace() or _endpoint(self.model.provider, url) != self.url:
            raise _unavailable()
        return key


async def _connection(
    db: AsyncSession, tenant: Tenant, org: Organization, role: str, *, availability: bool
) -> _Connection:
    if role not in ROLES:
        raise _unavailable()
    selected = await _setting(db, tenant, role)
    credential = await _credential(db, tenant, selected, availability=availability)
    model = await _registered_model(db, tenant, org, credential, selected)
    url = model.base_url
    if model.provider == "openai_compatible" and not url:
        url = f"{settings.skill_evaluation_litellm_origin}/v1"
    endpoint = _endpoint(model.provider, url)
    destination = CredentialDestination(tuple(credential.allowed_hosts or ()), empty_ok=False)
    try:
        check_destination(endpoint, destination)
    except OutboundBlockedError:
        raise _unavailable() from None
    return _Connection(selected, credential, model, endpoint)


async def resolve_answer_role(
    db: AsyncSession, ctx: OrgContext, role: str
) -> tuple[SystemLlmSetting, Credential]:
    tenant, org = await _scope(db, ctx)
    connection = await _connection(db, tenant, org, role, availability=False)
    return connection.setting, connection.credential


async def resolve_answer_key(
    db: AsyncSession, ctx: OrgContext, role: str
) -> evaluation_send.SavedKey:
    tenant, org = await _scope(db, ctx)
    return (await _connection(db, tenant, org, role, availability=True)).saved(tenant)


async def resolve_slot_routes(
    db: AsyncSession,
    ctx: OrgContext,
    *,
    grader_model_id: str = "text_primary",
    runner_model_id: str | None = None,
    has_grades: bool = True,
    availability: bool = False,
    direct: bool = False,
) -> dict[str, dict]:
    runner = grader_model_id if runner_model_id is None else runner_model_id
    if runner not in ROLES or grader_model_id not in ROLES:
        raise AppError("invalid_agent_options", "평가 모델을 다시 선택해 주세요.", 422)
    tenant, org = await _scope(db, ctx)
    roles = {"agent": runner}
    if has_grades:
        roles["grade"] = grader_model_id
    sources: dict[str, _Connection] = {}
    routes = {}
    for purpose, role in roles.items():
        if role not in sources:
            sources[role] = await _connection(db, tenant, org, role, availability=availability)
        routes[purpose] = sources[role].plan(purpose)
    if not availability:
        for source in sources.values():
            add_run_secrets([await source.key(db, tenant, direct=direct)])
    return routes


async def resolve_slot_provider(
    db: AsyncSession, ctx: OrgContext, plan: dict, slot: str
) -> tuple[dict, str, evaluation_send.SavedKey]:
    purpose = slot.partition("/")[0]
    options, slots, routes = plan.get("options"), plan.get("slots"), plan.get("slot_routes")
    if (
        plan.get("kind") != "agent"
        or plan.get("tenant") != str(ctx.tenant_id)
        or purpose not in LIMITS
        or not isinstance(slots, list)
        or slot not in slots
        or not isinstance(options, dict)
        or not isinstance(routes, dict)
        or purpose not in routes
        or plan.get("send_path") not in evaluation_send.PATHS
    ):
        raise _changed()
    role = options.get("runner_model_id") if purpose == "agent" else None
    if role is None:
        role = options.get("grader_model_id")
    if role not in ROLES:
        raise _changed()
    tenant, org = await _scope(db, ctx)
    source = await _connection(db, tenant, org, role, availability=False)
    route = source.plan(purpose)
    if routes[purpose] != route:
        raise _changed()
    key = await source.key(db, tenant, direct=plan["send_path"] == "legacy")
    return route, key, source.saved(tenant)
