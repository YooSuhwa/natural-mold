from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import update

from app.agent_runtime import evaluation_sandbox_policy
from app.agent_runtime.skill_builder.eval_cancellation import EvalRunCancelled
from app.authz.fake import FakeAuthz
from app.authz.service import AuthzService
from app.config import settings
from app.exceptions import AppError
from app.models.credential import Credential
from app.models.model import Model
from app.models.organization import OrganizationMember, Tenant
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationSet
from app.skills.intake import agent_plan, evaluation_send, grader_child
from tests.skill_intake.agent_plan_fixture import START, running, scenario, submission
from tests.skill_intake.test_agent_materials import SCRIPT


@pytest.fixture
async def accepted(db, client, monkeypatch, tmp_path):
    ctx, skill, cases = await scenario(db, client, monkeypatch, tmp_path)
    run, context = await running(db, ctx, skill, cases)
    return ctx, skill, cases, run, context


async def test_fifteen_minute_quote_then_one_hour_execution(db, monkeypatch, accepted):
    ctx, skill, cases, run, context = accepted
    plan = context.config["quote"]
    verified = await agent_plan.revalidate(db, context, initial=True)
    assert verified.source_hash == plan["source_hash"]
    assert verified.plan()["input_hashes"] == plan["input_hashes"]
    accepted_again = await agent_plan.consent(db, ctx, skill, cases, submission(plan), existing=run)
    assert accepted_again["consented_at"] == context.config["consented_at"]
    monkeypatch.setattr(agent_plan, "now", lambda: START + timedelta(minutes=15))
    for existing in (None, run):
        with pytest.raises(AppError) as expired:
            await agent_plan.consent(db, ctx, skill, cases, submission(plan), existing=existing)
        assert expired.value.code == "quote_expired"
    with pytest.raises(AppError) as expired_start:
        await agent_plan.revalidate(db, context, initial=True)
    assert expired_start.value.code == "quote_expired"
    monkeypatch.setattr(agent_plan, "now", lambda: START + timedelta(minutes=16))
    await agent_plan.revalidate(db, context, initial=False)
    monkeypatch.setattr(agent_plan, "now", lambda: START + timedelta(seconds=3599))
    await agent_plan.revalidate(db, context, initial=False)
    monkeypatch.setattr(agent_plan, "now", lambda: START + timedelta(hours=1))
    with pytest.raises(AppError) as unreserved:
        await agent_plan.revalidate(db, context, initial=True)
    assert unreserved.value.code == "quote_expired"
    with pytest.raises(AppError) as cutoff:
        await agent_plan.revalidate(db, context, initial=False)
    assert cutoff.value.code == "run_timeout"


@pytest.mark.parametrize(
    "change",
    [
        "model_rate",
        "activation",
        "command",
        "credential",
        "approval",
        "stopped",
        "source",
        "instructions",
        "evidence",
        "case",
        "cancel",
        "kind",
        "set",
        "expiry",
        "running",
        "runner_version",
        "policy_revision",
        "sandbox",
        "grader",
        "permission",
        "arm",
        "mount",
        "actor",
    ],
)
async def test_worker_must_read_current_conditions(db, accepted, monkeypatch, tmp_path, change):
    ctx, skill, cases, run, context = accepted
    if change == "model_rate":
        stmt = update(Model).values(cost_per_input_token=Decimal("0.0000010"))
    elif change == "mount":
        context.runtime_context.descriptors[skill.slug].description = "다른 실행 안내"
        stmt = None
    elif change == "actor":
        from uuid import uuid4

        context = replace(context, organization=replace(ctx, user_id=uuid4()))
        stmt = None
    elif change == "activation":
        stmt = (
            update(OrganizationMember)
            .where(OrganizationMember.user_id == ctx.user_id)
            .values(status="suspended")
        )
    elif change in ("command", "expiry", "arm"):
        config = deepcopy(context.config)
        if change == "command":
            config["command_consent"] = False
        elif change == "expiry":
            config["consented_at"] = (START - timedelta(hours=1)).isoformat()
        else:
            config["quote"]["trials"][0]["arm"] = "invalid"
        stmt = update(Run).where(Run.id == run.id).values(run_config=config)
        context = replace(context, config=config)
    elif change == "credential":
        stmt = update(Credential).where(Credential.is_system.is_(True)).values(status="auth_needed")
    elif change == "approval":
        stmt = update(Skill).where(Skill.id == skill.id).values(approval_default={"mode": "always"})
    elif change == "stopped":
        monkeypatch.setattr(settings, "execution_contract_stopped", True)
        stmt = None
    elif change == "source":
        (tmp_path / skill.storage_path / SCRIPT).write_bytes(b"edited")
        stmt = None
    elif change == "instructions":
        stmt = update(Skill).where(Skill.id == skill.id).values(description="변경한 지침")
    elif change == "evidence":
        stmt = update(Skill).where(Skill.id == skill.id).values(current_revision_id=None)
    elif change == "case":
        stmt = (
            update(SkillEvaluationSet)
            .where(SkillEvaluationSet.id == cases.id)
            .values(evals=[{"input": "이전 사례가 바뀜"}, *cases.evals[1:]])
        )
    elif change == "cancel":
        stmt = update(Run).where(Run.id == run.id).values(cancellation_requested_at=run.started_at)
    elif change == "kind":
        stmt = update(Run).where(Run.id == run.id).values(kind="answer")
    elif change == "set":
        stmt = (
            update(SkillEvaluationSet)
            .where(SkillEvaluationSet.id == cases.id)
            .values(generation_strategy={"hidden": True})
        )
    elif change == "running":
        stmt = update(Run).where(Run.id == run.id).values(status="failed")
    elif change == "runner_version":
        stmt = update(Run).where(Run.id == run.id).values(runner_version="different")
    elif change == "policy_revision":
        tenant = await db.get(Tenant, ctx.tenant_id)
        stmt = (
            update(Tenant)
            .where(Tenant.id == ctx.tenant_id)
            .values(
                settings={
                    **tenant.settings,
                    "skill_agent_evaluation": {"enabled": True, "revision": 2},
                }
            )
        )
    elif change == "sandbox":
        monkeypatch.setattr(evaluation_sandbox_policy, "evaluation_sandbox_enabled", lambda: False)
        stmt = None
    elif change == "grader":
        monkeypatch.setattr(grader_child, "MANIFEST_SHA256", "0" * 64)
        stmt = None
    else:
        allowed = frozenset({(f"user:{ctx.user_id}", "can_use", f"skill:{skill.id}")})
        monkeypatch.setattr(
            "app.authz.runtime._current", AuthzService(FakeAuthz(allowed=allowed), mode="enforce")
        )
        stmt = None
    if stmt is not None:
        await db.execute(stmt.execution_options(synchronize_session=False))
        await db.commit()
    for initial in (True, False):
        if change == "cancel":
            with pytest.raises(EvalRunCancelled):
                await agent_plan.revalidate(db, context, initial=initial)
        else:
            with pytest.raises(AppError) as blocked:
                await agent_plan.revalidate(db, context, initial=initial)
            assert blocked.value.code == "evaluation_changed"


@pytest.mark.parametrize("issued", ["legacy", "llm_gateway"])
async def test_original_send_path_survives_cutover(db, client, monkeypatch, tmp_path, issued):
    from tests.skill_intake.agent_plan_fixture import options

    ctx, skill, cases = await scenario(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(evaluation_send, "gateway", object())
    monkeypatch.setattr(evaluation_send, "new_path", lambda: issued)
    plan = await agent_plan.estimate(db, ctx, skill, cases, options())
    other = "llm_gateway" if issued == "legacy" else "legacy"
    monkeypatch.setattr(evaluation_send, "new_path", lambda: other)
    assert (await agent_plan.estimate(db, ctx, skill, cases, options()))["quote_id"] != plan[
        "quote_id"
    ]
    confirmed = await agent_plan.consent(db, ctx, skill, cases, submission(plan))
    assert confirmed["quote"] == plan
    monkeypatch.setattr(evaluation_send, "new_path", lambda: issued)
    run, context = await running(db, ctx, skill, cases)
    monkeypatch.setattr(evaluation_send, "new_path", lambda: other)
    await agent_plan.revalidate(db, context, initial=True)
    if issued == "llm_gateway":
        monkeypatch.setattr(evaluation_send, "gateway", None)
        with pytest.raises(AppError) as missing:
            await agent_plan.revalidate(db, context, initial=False)
        assert missing.value.code == "evaluation_changed"
    for bad in (None, other, "invalid"):
        config = deepcopy(context.config)
        if bad is None:
            del config["quote"]["send_path"]
        else:
            config["quote"]["send_path"] = bad
        await db.execute(update(Run).where(Run.id == run.id).values(run_config=config))
        await db.commit()
        with pytest.raises(AppError) as damaged:
            await agent_plan.revalidate(db, replace(context, config=config), initial=True)
        assert damaged.value.code == "evaluation_changed"


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"paid_consent": False}, "consent_required"),
        ({"external_consent": False}, "consent_required"),
        ({"command_consent": False}, "consent_required"),
        ({"budget_usd": "7.64313599"}, "quote_changed"),
        ({"budget_usd": "7.64313601"}, "quote_changed"),
        ({"expires_at": START + timedelta(minutes=14)}, "quote_changed"),
        ({"baseline_comparison": False}, "quote_changed"),
        ({"case_indexes": [2, 3]}, "quote_changed"),
        ({"repeats": 2}, "quote_changed"),
    ],
)
async def test_fresh_and_duplicate_submissions_require_same_consent(db, accepted, overrides, code):
    ctx, skill, cases, run, context = accepted
    data = submission(context.config["quote"], **overrides)
    for existing in (None, run):
        with pytest.raises(AppError) as invalid:
            await agent_plan.consent(db, ctx, skill, cases, data, existing=existing)
        assert invalid.value.code == code


async def test_duplicate_submission_cannot_replace_revoked_consent(db, accepted):
    ctx, skill, cases, run, context = accepted
    run.run_config = {**run.run_config, "command_consent": False}
    await db.commit()
    with pytest.raises(AppError) as invalid:
        await agent_plan.consent(
            db, ctx, skill, cases, submission(context.config["quote"]), existing=run
        )
    assert invalid.value.code == "quote_changed"
