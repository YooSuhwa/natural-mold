import json
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.config import settings
from app.exceptions import AppError
from app.models.execution_contract import Attempt
from app.skills.intake import agent_plan
from tests.skill_intake.agent_plan_fixture import START, options, scenario, submission
from tests.skill_intake.test_agent_materials import SECRET
from tests.skill_intake.test_evaluation_routes import ORIGIN, register


@pytest.mark.parametrize(
    ("indexes", "repeats", "trials", "calls", "maximum", "direct", "gateway"),
    [
        ([7, 2], 1, 4, 44, 48, "7.64313600", "0.38640000"),
        ([0, 1, 2], 1, 6, 66, 72, "11.46470400", "0.57960000"),
        ([0, 1, 2, 3, 4], 3, 30, 330, 360, "57.32352000", "2.89800000"),
    ],
)
@pytest.mark.parametrize("lite", [False, True])
async def test_same_role_estimate_and_consent(
    db,
    client,
    monkeypatch,
    tmp_path,
    indexes,
    repeats,
    trials,
    calls,
    maximum,
    direct,
    gateway,
    lite,
):
    model = {}
    if lite:
        model = {
            "provider": "openai_compatible",
            "url": ORIGIN + "/v1",
            "cost_in": "0.0000001",
            "cost_out": "0.0000005",
        }
        monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", ORIGIN)
        monkeypatch.setattr(settings, "skill_evaluation_litellm_call_max_usd", Decimal("0.0033"))
        monkeypatch.setattr(
            settings, "skill_agent_evaluation_litellm_call_max_usd", Decimal("0.009")
        )
    ctx, skill, cases = await scenario(db, client, monkeypatch, tmp_path, **model)
    data = options(case_indexes=indexes, repeats=repeats, runner_model_id="text_primary")
    plan = await agent_plan.estimate(db, ctx, skill, cases, data)
    shown = agent_plan.response(plan)
    assert shown.case_count == len(indexes)
    assert shown.case_indexes == sorted(indexes)
    assert (shown.max_trials, shown.model_call_count, shown.max_model_calls) == (
        trials,
        calls,
        maximum,
    )
    assert shown.estimated_seconds == calls * 5
    assert shown.timeout_seconds == 3600
    assert shown.trial_timeout_seconds == (600 if trials <= 6 else 120)
    assert shown.call_timeout_seconds == 60
    assert shown.estimated_tokens_in == trials * 524288
    assert shown.estimated_tokens_out == trials * 22528
    assert shown.maximum_usd == (gateway if lite else direct)
    assert shown.estimated_cost_usd == float(shown.maximum_usd)
    assert shown.expires_at == START + timedelta(minutes=15)
    assert shown.revision_id == str(skill.current_revision_id)
    assert shown.slot_models.agent == shown.slot_models.grade
    assert "runner_model_id" not in plan["options"]
    assert "실행용 과제" not in json.dumps(plan, ensure_ascii=False)
    assert SECRET not in json.dumps(plan)
    assert "synthetic-" not in json.dumps(plan)
    for private in (
        "base_url",
        "credential_id",
        "connection_revision",
        "https://",
        "slots",
        "cost_per_input_token",
    ):
        assert private not in shown.model_dump_json()
    assert not await db.scalar(select(Attempt))
    await agent_plan.preflight(db, ctx, skill)
    await db.refresh(cases, with_for_update=True)
    config = await agent_plan.consent(db, ctx, skill, cases, submission(plan))
    assert config["quote"] == plan
    assert config["budget"] == shown.maximum_usd
    assert not await db.scalar(select(Attempt))


async def test_separate_execution_and_grading_models(db, client, monkeypatch, tmp_path):
    ctx, skill, cases = await scenario(db, client, monkeypatch, tmp_path, provider="anthropic")
    await register(
        db,
        name="example-grader",
        role="text_fallback",
        supports_tools=False,
        cost_in="0.000001",
        cost_out="0.000005",
    )
    data = options(runner_model_id="text_primary", grader_model_id="text_fallback")
    plan = await agent_plan.estimate(db, ctx, skill, cases, data)
    shown = agent_plan.response(plan)
    assert shown.maximum_usd == "7.29907200"
    assert shown.provider == "anthropic"
    assert shown.runner_model == "example-runner"
    assert shown.slot_models.model_dump() == {
        "agent": {"provider": "anthropic", "model_name": "example-runner"},
        "grade": {"provider": "openai", "model_name": "example-grader"},
    }
    config = await agent_plan.consent(db, ctx, skill, cases, submission(plan))
    assert config["budget"] == "7.29907200"
    assert config["quote"]["slot_routes"]["grade"]["unit_usd"] == "0.02150400"
    assert config["quote"]["slot_routes"]["agent"]["unit_usd"] == "0.17817600"
    with pytest.raises(AppError) as changed:
        await agent_plan.consent(
            db, ctx, skill, cases, submission(plan, grader_model_id="text_primary")
        )
    assert changed.value.code == "quote_changed"


async def test_no_grader_model_for_negative_selection(db, client, monkeypatch, tmp_path):
    ctx, skill, cases = await scenario(db, client, monkeypatch, tmp_path)
    cases.evals = [{"input": "별도 요청", "expected_skill": "", "expected": "무관"}]
    await db.commit()
    data = options(
        case_indexes=[0], runner_model_id="text_primary", grader_model_id="text_fallback"
    )
    plan = await agent_plan.estimate(db, ctx, skill, cases, data)
    assert plan["options"]["baseline_comparison"] is True
    assert plan["negative_indexes"] == [0]
    assert "grade" not in plan["slot_routes"]
    assert "grade" not in agent_plan.response(plan).slot_models.model_dump()
    assert agent_plan.response(plan).uses_baseline_comparison is False
    assert (plan["calls"], plan["maximum"], plan["cost"]) == (10, 10, "1.78176000")
    await agent_plan.consent(db, ctx, skill, cases, submission(plan))


async def test_shorter_limits_apply_to_each_trial_and_call(db, client, monkeypatch, tmp_path):
    ctx, skill, cases = await scenario(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "skill_agent_evaluation_run_timeout_seconds", 60)
    plan = await agent_plan.estimate(db, ctx, skill, cases, options())
    shown = agent_plan.response(plan)
    assert (shown.timeout_seconds, shown.trial_timeout_seconds, shown.call_timeout_seconds) == (
        60,
        15,
        15,
    )
    monkeypatch.setattr(settings, "skill_evaluation_case_timeout_seconds", 10)
    with pytest.raises(AppError) as changed:
        await agent_plan.consent(db, ctx, skill, cases, submission(plan))
    assert changed.value.code == "quote_changed"
    updated = await agent_plan.estimate(db, ctx, skill, cases, options())
    assert agent_plan.response(updated).call_timeout_seconds == 10
