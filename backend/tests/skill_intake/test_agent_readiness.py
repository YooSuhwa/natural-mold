from decimal import Decimal

import pytest
from sqlalchemy import select

from app.agent_runtime import evaluation_sandbox_policy, skill_sandbox
from app.authz.fake import FakeAuthz
from app.authz.service import AuthzService
from app.config import settings
from app.exceptions import AppError
from app.models.model import Model
from app.models.organization import Organization, Tenant
from app.models.resource_policy import ResourcePolicy
from app.models.user import User
from app.services import system_credential_resolver
from app.skills.intake import agent_plan, rule_grader
from app.tools.keys import builtin_key
from tests.skill_intake.agent_plan_fixture import options, scenario, submission
from tests.skill_intake.test_evaluation_routes import register


@pytest.fixture
async def target(db, client, monkeypatch, tmp_path):
    return await scenario(db, client, monkeypatch, tmp_path)


async def availability(db, ctx, skill, **extra):
    return await agent_plan.availability(db, ctx, skill, grader_model_id="text_primary", **extra)


async def test_availability_needs_edit_and_never_opens_secrets_or_runs_commands(
    db, target, monkeypatch
):
    ctx, skill, _ = target

    async def forbidden(*args, **kwargs):
        pytest.fail("가용성 조회에서 모델 키를 읽거나 채점 명령을 실행했습니다.")

    monkeypatch.setattr(system_credential_resolver, "open_model_key", forbidden)
    monkeypatch.setattr(rule_grader, "grader_available", forbidden)
    allowed = frozenset({(f"user:{ctx.user_id}", "can_use", f"skill:{skill.id}")})
    limited = AuthzService(FakeAuthz(allowed=allowed), mode="enforce")
    denied = await availability(db, ctx, skill, authz=limited)
    assert not denied.available
    assert denied.reason_code == "permission_required"
    ready = await agent_plan.availability(
        db, ctx, skill, grader_model_id="text_fallback", runner_model_id="text_primary"
    )
    assert ready.available
    assert ready.reason_code is None
    assert not db.in_transaction()


async def _restrict(db, ctx, skill, monkeypatch, change):
    tenant = await db.get(Tenant, ctx.tenant_id)
    if change == "all":
        monkeypatch.setattr(settings, "skill_evaluation_enabled", False)
    elif change == "stop":
        monkeypatch.setattr(settings, "execution_contract_stopped", True)
    elif change == "organization":
        organization = await db.get(Organization, ctx.org_id)
        monkeypatch.setattr(
            organization, "settings", {"features": {"skill_agent_evaluation": False}}
        )
    elif change == "user":
        user = await db.get(User, ctx.user_id)
        monkeypatch.setattr(user, "preferences", {"skill_agent_evaluation": False})
    elif change == "skill_approval":
        monkeypatch.setattr(skill, "approval_default", {"mode": "always"})
    elif change == "tool_lock":
        lock = ResourcePolicy(
            tenant_id=ctx.tenant_id,
            resource_key=builtin_key("execute_in_skill"),
            allowed_modes=["always"],
        )
        db.add(lock)
        return lock
    else:
        restrictions = {
            "company": {"skill_agent_evaluation": {"enabled": False, "revision": 1}},
            "company_execution": {"features": {"chat.execution_contract": False}},
            "run_stop": {"skill_intake": {"execution_stopped": True}},
            "script": {"skill_intake": {"scripts": "block"}},
            "artifact": {"runtime_capabilities": {"artifact_write": "disabled"}},
            "always": {"guardrails": {"mode": "open", "always_ask_tools": ["execute_in_skill"]}},
            "tool_block": {
                "guardrails": {"mode": "open", "tool_risk": {"code_execution": "block"}}
            },
            "approval": {
                "guardrails": {"mode": "open", "tool_risk": {"code_execution": "approval"}}
            },
        }
        monkeypatch.setattr(tenant, "settings", {**tenant.settings, **restrictions[change]})
    return None


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("all", "evaluation_disabled"),
        ("stop", "evaluation_disabled"),
        ("organization", "agent_evaluation_disabled"),
        ("user", "agent_evaluation_disabled"),
        ("company", "agent_evaluation_disabled"),
        ("company_execution", "evaluation_disabled"),
        ("script", "skill_held"),
        ("run_stop", "evaluation_disabled"),
        ("approval", "approval_required"),
        ("tool_block", "approval_required"),
        ("skill_approval", "approval_required"),
        ("always", "approval_required"),
        ("tool_lock", "approval_required"),
        ("artifact", "approval_required"),
    ],
)
async def test_explicit_restrictions_override_defaults(db, target, monkeypatch, change, code):
    ctx, skill, cases = target
    with monkeypatch.context() as restricted:
        lock = await _restrict(db, ctx, skill, restricted, change)
        await db.commit()
        blocked = await availability(db, ctx, skill)
        assert not blocked.available
        assert blocked.reason_code == code
        with pytest.raises(AppError) as error:
            await agent_plan.estimate(db, ctx, skill, cases, options())
        assert error.value.code == code
    if lock is not None:
        await db.delete(lock)
    await db.commit()
    assert (await availability(db, ctx, skill)).available
    plan = await agent_plan.estimate(db, ctx, skill, cases, options())
    approved = await agent_plan.consent(db, ctx, skill, cases, submission(plan))
    assert approved["quote"] == plan


async def test_availability_recovers_but_old_quote_requires_new_consent(db, target):
    ctx, skill, cases = target
    plan = await agent_plan.estimate(db, ctx, skill, cases, options())
    tenant = await db.get(Tenant, ctx.tenant_id)
    for enabled, revision in [(False, 1), (True, 2)]:
        tenant.settings = {
            **tenant.settings,
            "skill_agent_evaluation": {"enabled": enabled, "revision": revision},
        }
        await db.commit()
        status = await availability(db, ctx, skill)
        assert status.available is enabled
        with pytest.raises(AppError) as denied:
            await agent_plan.consent(db, ctx, skill, cases, submission(plan))
        assert denied.value.code == ("quote_changed" if enabled else "agent_evaluation_disabled")
    updated = await agent_plan.estimate(db, ctx, skill, cases, options())
    assert plan["quote_id"] != updated["quote_id"]
    assert plan["skill"] == updated["skill"]
    assert plan["cost"] == updated["cost"]
    await agent_plan.consent(db, ctx, skill, cases, submission(updated))


@pytest.mark.parametrize(
    ("dependency", "reason"),
    [
        ("sandbox", "sandbox_unavailable"),
        ("engine", "unsupported_skill"),
        ("grader", "grader_unavailable"),
        ("blocked", "sandbox_unavailable"),
        ("tools", "agent_tools_unsupported"),
        ("cost", "pricing_unavailable"),
        ("limit", "context_limit"),
    ],
)
async def test_only_unavailable_connection_is_blocked_and_recovers(
    db, target, dependency, reason, monkeypatch
):
    ctx, skill, cases = target
    model = await db.scalar(select(Model).filter_by(model_name="example-runner"))
    await register(db, name="fallback", role="text_fallback")

    async def unsupported(scripts):
        assert not db.in_transaction()
        return reason

    async def unavailable():
        assert not db.in_transaction()
        return False

    with monkeypatch.context() as moved:
        if dependency == "sandbox":
            moved.setattr(evaluation_sandbox_policy, "evaluation_sandbox_enabled", lambda: False)
        elif dependency in {"engine", "blocked"}:
            moved.setattr(skill_sandbox, "evaluation_sandbox_reason", unsupported)
        elif dependency == "grader":
            moved.setattr(rule_grader, "grader_configured", lambda: False)
            moved.setattr(rule_grader, "grader_available", unavailable)
        else:
            if dependency == "tools":
                model.supports_function_calling = False
            elif dependency == "cost":
                model.cost_per_input_token = None
            else:
                model.context_window = 2050
            await db.commit()
            fallback = await availability(db, ctx, skill, runner_model_id="text_fallback")
            assert fallback.available
        status = await availability(db, ctx, skill)
        assert not status.available
        assert status.reason_code == reason
        with pytest.raises(AppError) as error:
            await agent_plan.estimate(db, ctx, skill, cases, options())
        assert error.value.code == reason
    model.supports_function_calling = True
    model.cost_per_input_token = Decimal("0.000003")
    model.context_window = 8192
    model.max_output_tokens = 512
    await db.commit()
    assert (await availability(db, ctx, skill)).available
    plan = await agent_plan.estimate(db, ctx, skill, cases, options())
    assert plan["slot_routes"]["agent"]["input_limit"] == 7680
    assert plan["tokens_in"] == 48 * 7680
    assert plan["tokens_out"] == 48 * 512


async def test_oversize_first_message_and_grading_context_stop_before_consent(db, target):
    ctx, skill, cases = target
    cases.evals = [
        {"input": "가" * 17000},
        {"input": "질문", "expected": "가" * 5700},
        {"input": "별도 질문"},
    ]
    await db.commit()
    for index in (0, 1):
        with pytest.raises(AppError) as too_large:
            await agent_plan.estimate(db, ctx, skill, cases, options(case_indexes=[index]))
        assert too_large.value.code == "context_limit"
    plan = await agent_plan.estimate(db, ctx, skill, cases, options(case_indexes=[2]))
    assert plan["maximum"] == 20
