import json
from decimal import Decimal
from typing import TypedDict
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import event, update

from app.authz.company_catalog import CREDENTIAL_ORGS_KEY, MODEL_ORGS_KEY, with_designation
from app.authz.platform_scope import PlatformScope
from app.config import _settings_from_env_file, settings
from app.credentials.creation import CredentialCreation
from app.exceptions import AppError
from app.models.credential import Credential
from app.models.model import Model
from app.models.organization import Organization, Tenant
from app.models.system_llm_setting import SystemLlmSetting
from app.services import system_credential_resolver
from app.skills.intake.evaluation_routes import resolve_slot_provider, resolve_slot_routes
from tests.authz.e07_support import credential, foreign_tenant, set_limit
from tests.authz.unit_scope_fixture import create_test_credential, ensure_unit_scope
from tests.conftest import override_get_current_user

AGENT = "agent/2/0/with_skill/0"
GRADE = "grade/2/0/with_skill/0"
ORIGIN = "https://billing.example.invalid"


class ModelChoice(TypedDict):
    runner_model_id: str
    grader_model_id: str


CHOICE: ModelChoice = {"runner_model_id": "text_primary", "grader_model_id": "text_fallback"}


@pytest.fixture
async def ctx(db):
    context = await ensure_unit_scope(db, await override_get_current_user())
    await db.commit()
    return context


async def register(
    db,
    *,
    name="example-runner",
    role="text_primary",
    provider="openai",
    supports_tools=True,
    url=None,
    cost_in="0.000003",
    cost_out="0.000015",
):
    data = {"api_key": f"synthetic-{name}"}
    if url is not None:
        data["base_url"] = url
    key = await create_test_credential(
        db, CredentialCreation(provider, name, data), PlatformScope()
    )
    model = Model(
        provider=provider,
        model_name=name,
        display_name=name,
        supports_function_calling=supports_tools,
        cost_per_input_token=Decimal(cost_in),
        cost_per_output_token=Decimal(cost_out),
    )
    choice = SystemLlmSetting(role=role, model_name=name, credential_id=key.id)
    db.add_all([choice, model])
    await db.commit()
    return model, choice, key


def quote(ctx, routes, **options):
    return {
        "kind": "agent",
        "tenant": str(ctx.tenant_id),
        "send_path": "legacy",
        "slots": [AGENT, GRADE] if "grade" in routes else [AGENT],
        "slot_routes": routes,
        "options": {"grader_model_id": "text_primary", **options},
    }


async def test_quote_one_role_for_both_costs_and_shrink_requested_limits(db, ctx):
    model, _, _ = await register(db)
    routes = await resolve_slot_routes(db, ctx)
    agent, grade = routes["agent"], routes["grade"]
    assert (agent["input_limit"], agent["output_limit"]) == (49152, 2048)
    assert (grade["input_limit"], grade["output_limit"]) == (16384, 1024)
    assert agent["unit_usd"] == "0.17817600"
    assert grade["unit_usd"] == "0.06451200"
    assert Decimal(agent["unit_usd"]) * 60 + Decimal(grade["unit_usd"]) * 12 == Decimal(
        "11.46470400"
    )
    model.context_window = 8192
    model.max_output_tokens = 512
    await db.commit()
    smaller = await resolve_slot_routes(db, ctx)
    assert smaller["agent"]["input_limit"] == 7680
    assert smaller["grade"]["output_limit"] == 512
    with pytest.raises(AppError, match="평가 조건"):
        await resolve_slot_provider(db, ctx, quote(ctx, routes), AGENT)


@pytest.mark.parametrize("availability", [False, True])
async def test_text_only_model_grades_but_cannot_execute(db, ctx, availability):
    await register(db, provider="anthropic", url="https://api.anthropic.com/v1/")
    await register(
        db,
        role="text_fallback",
        name="example-grader",
        supports_tools=False,
        cost_in="0.000001",
        cost_out="0.000005",
    )
    routes = await resolve_slot_routes(db, ctx, **CHOICE, availability=availability)
    agent, grade = routes["agent"], routes["grade"]
    assert agent["base_url"] == "https://api.anthropic.com"
    assert grade["base_url"] == "https://api.openai.com/v1"
    assert (agent["provider"], grade["provider"]) == ("anthropic", "openai")
    assert (agent["unit_usd"], grade["unit_usd"]) == ("0.17817600", "0.02150400")
    assert Decimal(agent["unit_usd"]) * 40 + Decimal(grade["unit_usd"]) * 8 == Decimal("7.299072")
    assert "synthetic" not in json.dumps(routes)
    with pytest.raises(AppError) as refused:
        await resolve_slot_routes(
            db,
            ctx,
            runner_model_id="text_fallback",
            grader_model_id="text_primary",
            availability=availability,
        )
    assert refused.value.code == "agent_tools_unsupported"
    plan = quote(ctx, routes, **CHOICE)
    for slot, route, name in ((AGENT, agent, "runner"), (GRADE, grade, "grader")):
        actual, key, saved = await resolve_slot_provider(db, ctx, plan, slot)
        assert (actual, key) == (route, f"synthetic-example-{name}")
        assert str(saved.credential_id) == route["credential_id"]
        model = await db.get_one(Model, saved.model_id)
        assert model.model_name == f"example-{name}"
    routes.update(agent=grade, grade=agent)
    for slot in (AGENT, GRADE):
        with pytest.raises(AppError, match="평가 조건"):
            await resolve_slot_provider(db, ctx, plan, slot)


async def test_no_grading_target_does_not_need_a_grading_role(db, ctx):
    await register(db)
    with pytest.raises(AppError):
        await resolve_slot_routes(db, ctx, **CHOICE)
    routes = await resolve_slot_routes(db, ctx, **CHOICE, has_grades=False)
    assert "grade" not in routes
    plan = quote(ctx, routes, **CHOICE)
    actual, *_ = await resolve_slot_provider(db, ctx, plan, AGENT)
    assert actual["role"] == "text_primary"
    with pytest.raises(AppError, match="평가 조건"):
        await resolve_slot_provider(db, ctx, plan, GRADE)


@pytest.mark.parametrize("provider", ["openai", "anthropic", "openai_compatible"])
async def test_availability_does_not_load_key_material(db, ctx, monkeypatch, provider):
    base = ORIGIN + "/v1" if provider == "openai_compatible" else None
    await register(db, provider=provider, url=base)
    monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", ORIGIN)
    monkeypatch.setattr(settings, "skill_evaluation_litellm_call_max_usd", Decimal("0.2"))
    statements = []

    def check(statement):
        statements.append(str(statement.statement))

    async def unavailable(*args, **kwargs):
        pytest.fail("가용성 조회에서 키를 열었습니다.")

    db.expunge_all()
    event.listen(db.sync_session, "do_orm_execute", check)
    try:
        with monkeypatch.context() as guarded:
            guarded.setattr(system_credential_resolver, "open_model_key", unavailable)
            peek = await resolve_slot_routes(db, ctx, availability=True)
    finally:
        event.remove(db.sync_session, "do_orm_execute", check)
    assert statements
    for statement in statements:
        assert "data_encrypted" not in statement
        assert "data_keys" not in statement
    assert peek == await resolve_slot_routes(db, ctx)


async def test_company_selection_never_borrows_another_role_or_company(db, ctx):
    model, _, platform = await register(db)
    inherited = await resolve_slot_routes(db, ctx)
    assert inherited["agent"]["credential_id"] == str(platform.id)
    with pytest.raises(AppError):
        await resolve_slot_routes(db, ctx, grader_model_id="text_fallback")
    await set_limit(db, allow_system_models=False)
    with pytest.raises(AppError):
        await resolve_slot_routes(db, ctx)
    own = await credential(db, tenant_id=ctx.tenant_id, key="company-key")
    company = SystemLlmSetting(
        tenant_id=ctx.tenant_id,
        credential_id=own.id,
        role="text_primary",
        model_name=model.model_name,
    )
    db.add(company)
    await db.commit()
    routes = await resolve_slot_routes(db, ctx)
    assert routes["agent"]["credential_id"] == str(own.id)
    _, key, saved = await resolve_slot_provider(db, ctx, quote(ctx, routes), AGENT)
    assert key == "company-key"
    assert (saved.credential_id, saved.model_id) == (own.id, None)
    company.credential_id = platform.id
    await db.commit()
    with pytest.raises(AppError):
        await resolve_slot_routes(db, ctx)
    await set_limit(db, allow_system_models=True)
    foreign = await credential(db, tenant_id=await foreign_tenant(db))
    company.credential_id = foreign.id
    await db.commit()
    with pytest.raises(AppError):
        await resolve_slot_routes(db, ctx)
    company.credential_id = None
    await db.commit()
    with pytest.raises(AppError):
        await resolve_slot_routes(db, ctx)
    company.model_name = None
    await db.commit()
    inherited_again = await resolve_slot_routes(db, ctx)
    assert inherited_again["agent"]["credential_id"] == str(platform.id)


async def test_company_model_and_key_designations_must_reach_the_current_org(db, ctx):
    company_key = await credential(db, tenant_id=ctx.tenant_id, key="company-key")
    _, choice, _ = await register(db)
    tenant = await db.get_one(Tenant, ctx.tenant_id)
    row = Model(
        provider="openai",
        tenant_id=tenant.id,
        model_name=choice.model_name,
        display_name="Company model",
        supports_function_calling=True,
        cost_per_input_token=Decimal("0.000001"),
        cost_per_output_token=Decimal("0.000005"),
    )
    company = SystemLlmSetting(
        role="text_primary",
        tenant_id=tenant.id,
        model_name=choice.model_name,
        credential_id=company_key.id,
    )
    db.add_all([row, company])
    await db.commit()
    with pytest.raises(AppError):
        await resolve_slot_routes(db, ctx)
    tenant.settings = with_designation(tenant.settings, MODEL_ORGS_KEY, row.id, [ctx.org_id])
    tenant.settings = with_designation(tenant.settings, CREDENTIAL_ORGS_KEY, company_key.id, [])
    await db.commit()
    with pytest.raises(AppError):
        await resolve_slot_routes(db, ctx)
    tenant.settings = with_designation(
        tenant.settings, CREDENTIAL_ORGS_KEY, company_key.id, [ctx.org_id]
    )
    await db.commit()
    routes = await resolve_slot_routes(db, ctx)
    assert routes["grade"]["unit_usd"] == "0.02150400"
    org = await db.get_one(Organization, ctx.org_id)
    org.settings = {
        "catalog_policy": {"items": [{"id": str(row.id), "type": "model", "enabled": False}]}
    }
    await db.commit()
    with pytest.raises(AppError):
        await resolve_slot_provider(db, ctx, quote(ctx, routes), AGENT)


@pytest.mark.parametrize("change", ["rate", "version", "disabled", "role", "scope", "host"])
async def test_prepared_provider_must_still_match_quote(db, ctx, change):
    model, choice, key = await register(db)
    routes = await resolve_slot_routes(db, ctx)
    plan = quote(ctx, routes)
    if change == "rate":
        await db.execute(
            update(Model)
            .where(Model.id == model.id)
            .values(cost_per_input_token=Decimal("0.000002"))
            .execution_options(synchronize_session=False)
        )
    elif change == "version":
        await db.execute(
            update(Credential)
            .where(Credential.id == key.id)
            .values(name="reconnected")
            .execution_options(synchronize_session=False)
        )
    elif change == "disabled":
        key.status = "auth_needed"
    elif change == "role":
        choice.role = "text_fallback"
    elif change == "scope":
        plan["tenant"] = str(uuid4())
    elif change == "host":
        key.allowed_hosts = ["another.invalid"]
    await db.commit()
    with pytest.raises(AppError):
        await resolve_slot_provider(db, ctx, plan, AGENT)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cost_per_input_token", None),
        ("cost_per_output_token", Decimal(0)),
        ("context_window", 100),
        ("max_output_tokens", 0),
        ("supports_function_calling", None),
        ("input_modalities", ["image"]),
        ("output_modalities", ["audio"]),
        ("is_visible", False),
        ("base_url", "https://unapproved.example.invalid/v1"),
    ],
)
async def test_missing_pricing_or_model_support_only_blocks_that_choice(db, ctx, field, value):
    model, _, _ = await register(db)
    await register(db, role="text_fallback", name="other-model")
    setattr(model, field, value)
    await db.commit()
    with pytest.raises(AppError):
        await resolve_slot_routes(db, ctx, availability=True)
    other = await resolve_slot_routes(db, ctx, grader_model_id="text_fallback")
    assert other["agent"]["model_name"] == "other-model"


async def register_gateway(db, monkeypatch):
    monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", ORIGIN)
    monkeypatch.setattr(settings, "skill_evaluation_litellm_call_max_usd", Decimal("0.00330000"))
    monkeypatch.setattr(settings, "skill_agent_evaluation_litellm_call_max_usd", Decimal("0.009"))
    return await register(
        db,
        provider="openai_compatible",
        url=ORIGIN + "/v1/",
        cost_in="0.00000015",
        cost_out="0.00000060",
    )


async def test_litellm_fee_limit_per_purpose_and_omitted_execution_limit(db, monkeypatch, ctx):
    await register_gateway(db, monkeypatch)
    routes = await resolve_slot_routes(db, ctx)
    agent, grade = routes["agent"], routes["grade"]
    assert (agent["unit_usd"], grade["unit_usd"]) == ("0.00900000", "0.00330000")
    assert Decimal(agent["unit_usd"]) * 60 + Decimal(grade["unit_usd"]) * 12 == Decimal("0.5796")
    assert (agent["cost_per_input_token"], agent["cost_per_output_token"]) == (
        "0.00000015",
        "0.00000060",
    )
    assert agent["base_url"] == ORIGIN + "/v1"
    monkeypatch.setattr(settings, "skill_agent_evaluation_litellm_call_max_usd", None)
    with pytest.raises(AppError):
        await resolve_slot_routes(db, ctx)
    monkeypatch.setattr(settings, "skill_evaluation_litellm_call_max_usd", Decimal("0.009"))
    inherited = await resolve_slot_routes(db, ctx)
    assert inherited["agent"]["unit_usd"] == inherited["grade"]["unit_usd"] == "0.00900000"
    with pytest.raises(AppError, match="평가 조건"):
        await resolve_slot_provider(db, ctx, quote(ctx, routes), GRADE)


@pytest.mark.parametrize("value", ["0.0086", "0.00", "-1", "0.009000001", "NaN"])
async def test_litellm_execution_ceiling_must_cover_all_fees(db, monkeypatch, ctx, value):
    await register_gateway(db, monkeypatch)
    monkeypatch.setattr(settings, "skill_agent_evaluation_litellm_call_max_usd", Decimal(value))
    with pytest.raises(AppError):
        await resolve_slot_routes(db, ctx, availability=True)


async def test_litellm_never_pays_for_a_missing_grade(db, ctx, monkeypatch):
    await register_gateway(db, monkeypatch)
    monkeypatch.setattr(settings, "skill_evaluation_litellm_call_max_usd", None)
    routes = await resolve_slot_routes(db, ctx, has_grades=False)
    assert "grade" not in routes
    with pytest.raises(AppError):
        await resolve_slot_routes(db, ctx)
    monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", "https://changed.invalid")
    with pytest.raises(AppError):
        await resolve_slot_provider(db, ctx, quote(ctx, routes), AGENT)


@pytest.mark.parametrize("provider", ["openai", "anthropic", "openai_compatible"])
async def test_model_endpoint_must_match_credential_before_approval(db, ctx, monkeypatch, provider):
    monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", ORIGIN)
    monkeypatch.setattr(settings, "skill_evaluation_litellm_call_max_usd", Decimal("0.2"))
    await register(db, provider=provider, url="https://wrong.invalid/v1")
    with pytest.raises(AppError):
        await resolve_slot_routes(db, ctx)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("kind", "answer"),
        ("options", None),
        ("options", {"grader_model_id": "image"}),
        ("slot_routes", []),
        ("slots", AGENT),
        ("slots", [GRADE]),
        ("send_path", "unknown"),
    ],
)
async def test_incomplete_or_unplanned_slot_cannot_open_a_key(db, ctx, monkeypatch, field, value):
    await register(db)
    routes = await resolve_slot_routes(db, ctx, availability=True)
    plan = quote(ctx, routes)
    plan[field] = value

    async def unavailable(*args, **kwargs):
        pytest.fail("예약이 일치하지 않는데 모델 키를 열었습니다.")

    monkeypatch.setattr(system_credential_resolver, "open_model_key", unavailable)
    with pytest.raises(AppError, match="평가 조건"):
        await resolve_slot_provider(db, ctx, plan, AGENT)


async def test_duplicate_pricing_fails_closed_until_exact_model_can_be_resolved(db, ctx):
    model, _, _ = await register(db)
    duplicate = Model(
        provider=model.provider,
        model_name=model.model_name,
        display_name="Duplicate price",
        supports_function_calling=True,
        cost_per_input_token=Decimal("0.000001"),
        cost_per_output_token=Decimal("0.000005"),
    )
    db.add(duplicate)
    await db.commit()
    with pytest.raises(AppError):
        await resolve_slot_routes(db, ctx)
    await db.delete(duplicate)
    await db.commit()
    recovered = await resolve_slot_routes(db, ctx)
    assert recovered["agent"]["unit_usd"] == "0.17817600"


def test_litellm_example_values_are_optional_and_validate_limits(monkeypatch):
    monkeypatch.setenv("SKILL_EVALUATION_LITELLM_ORIGIN", "")
    monkeypatch.setenv("SKILL_EVALUATION_LITELLM_CALL_MAX_USD", "")
    monkeypatch.setenv("SKILL_AGENT_EVALUATION_LITELLM_CALL_MAX_USD", "")
    omitted = _settings_from_env_file(None)
    assert omitted.skill_evaluation_litellm_origin is None
    assert omitted.skill_evaluation_litellm_call_max_usd is None
    assert omitted.skill_agent_evaluation_litellm_call_max_usd is None
    monkeypatch.setenv("SKILL_EVALUATION_LITELLM_ORIGIN", ORIGIN)
    monkeypatch.setenv("SKILL_EVALUATION_LITELLM_CALL_MAX_USD", "0.00330000")
    monkeypatch.setenv("SKILL_AGENT_EVALUATION_LITELLM_CALL_MAX_USD", "0.00900000")
    configured = _settings_from_env_file(None)
    assert configured.skill_evaluation_litellm_origin == ORIGIN
    assert configured.skill_evaluation_litellm_call_max_usd == Decimal("0.00330000")
    assert configured.skill_agent_evaluation_litellm_call_max_usd == Decimal("0.00900000")
    for invalid in ("0", "-1", "0.009000001", "NaN"):
        monkeypatch.setenv("SKILL_AGENT_EVALUATION_LITELLM_CALL_MAX_USD", invalid)
        with pytest.raises(ValidationError):
            _settings_from_env_file(None)


async def test_litellm_respects_enforced_credential_host_policy(db, ctx, monkeypatch):
    _, _, key = await register_gateway(db, monkeypatch)
    monkeypatch.setattr(settings, "credential_empty_hosts_policy", "enforce")
    with pytest.raises(AppError):
        await resolve_slot_routes(db, ctx, availability=True)
    key.allowed_hosts = ["billing.example.invalid"]
    await db.commit()
    routes = await resolve_slot_routes(db, ctx)
    assert routes["agent"]["base_url"] == ORIGIN + "/v1"


async def test_direct_cache_price_pins_both_roles_and_reserves_the_highest_input_rate(db, ctx):
    model, _, _ = await register(db)
    older = await resolve_slot_routes(db, ctx)
    assert "cost_per_cache_read_token" not in older["agent"]
    model.cost_per_cache_read_token = Decimal("0.00000010")
    await db.commit()
    lower = await resolve_slot_routes(db, ctx)
    for name in ("agent", "grade"):
        assert lower[name]["cost_per_cache_read_token"] == "0.00000010"
        assert lower[name]["price_version"] != older[name]["price_version"]
        assert lower[name]["unit_usd"] == older[name]["unit_usd"]
    model.cost_per_cache_read_token = Decimal("0.00000400")
    await db.commit()
    for slot in (AGENT, GRADE):
        with pytest.raises(AppError, match="평가 조건"):
            await resolve_slot_provider(db, ctx, quote(ctx, lower), slot)
    higher = await resolve_slot_routes(db, ctx)
    assert higher["agent"]["unit_usd"] == "0.22732800"
    assert higher["grade"]["unit_usd"] == "0.08089600"
    model.cost_per_cache_read_token = Decimal("-0.00000001")
    await db.commit()
    with pytest.raises(AppError) as error:
        await resolve_slot_routes(db, ctx)
    assert error.value.code == "pricing_unavailable"
