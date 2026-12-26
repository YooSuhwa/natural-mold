from copy import deepcopy
from dataclasses import replace
from datetime import datetime

import pytest

from app.agent_runtime import skill_evaluation_tools
from app.exceptions import AppError
from app.skills.intake import agent_grade, agent_plan, agent_quote, paid
from tests.skill_intake.agent_plan_fixture import running, scenario, submission


def revised(original, field):
    base = deepcopy(original)
    expires = datetime.fromisoformat(base.pop("expires"))
    path = base.pop("send_path")
    del base["quote_id"]
    assert agent_quote.signed(base, expires, path) == original
    target = base
    *parts, key = field.split(".")
    for part in parts:
        target = target[part]
    value = target[key]
    if isinstance(value, list):
        target[key] = list(reversed(value))
    elif isinstance(value, int):
        target[key] = value - 1 if value > 1 else value + 1
    else:
        target[key] = f"{value}-updated"
    return agent_quote.signed(base, expires, path)


@pytest.mark.parametrize("changed_role", ["agent", "grade"])
async def test_changed_instructions_require_fresh_consent_before_start_or_resume(
    db, client, monkeypatch, tmp_path, changed_role
):
    ctx, skill, cases = await scenario(db, client, monkeypatch, tmp_path)
    with monkeypatch.context() as earlier:
        if changed_role == "agent":
            earlier.setattr(skill_evaluation_tools, "_PROMPT", "이전에 승인한 실행 지침")
        else:
            earlier.setattr(
                agent_grade, "grading_instructions", lambda: paid.grading_prompt("independent-5")
            )
        _, context = await running(db, ctx, skill, cases)
        await agent_plan.revalidate(db, context, initial=True)

    with pytest.raises(AppError) as changed:
        await agent_plan.consent(db, ctx, skill, cases, submission(context.config["quote"]))
    assert changed.value.code == "quote_changed"
    for initial in (True, False):
        with pytest.raises(AppError) as rejected:
            await agent_plan.revalidate(db, context, initial=initial)
        assert rejected.value.code == "evaluation_changed"


@pytest.mark.parametrize(
    "field",
    [
        "tenant",
        "org",
        "user",
        "skill_id",
        "skill.inspection.report_digest",
        "content_hash",
        "set",
        "set_version",
        "cases",
        "selection",
        "source_hash",
        "skill_hash",
        "input_hashes.2",
        "input_hashes.7",
        "filter_version",
        "policy_revision",
        "policy_hash",
        "intake_version",
        "tool_version",
        "prompt",
        "runner_version",
        "grader_version",
        "sandbox",
        "trials",
        "slots",
        "max_commands",
        "max_steps",
        "max_tools",
        "max_batch",
        "result_bytes",
        "trial_timeout",
        "file_bytes",
        "tokens_in",
        "tokens_out",
        "slot_routes.agent.input_limit",
        "slot_routes.grade.output_limit",
        "slot_routes.grade.model_name",
        "slot_routes.agent.role",
        "slot_routes.agent.setting_revision",
        "slot_routes.grade.cost_per_input_token",
        "slot_routes.agent.cost_per_output_token",
        "slot_routes.grade.provider",
        "slot_routes.agent.base_url",
        "slot_routes.grade.transport",
        "slot_routes.agent.credential_id",
        "slot_routes.grade.connection_revision",
        "slot_routes.agent.price_version",
        "slot_routes.grade.unit_usd",
    ],
)
async def test_each_pin_changes_the_quote_and_blocks_consent_and_execution(
    db, client, monkeypatch, tmp_path, field
):
    ctx, skill, cases = await scenario(db, client, monkeypatch, tmp_path)
    run, context = await running(db, ctx, skill, cases)
    original = context.config["quote"]
    plan = revised(original, field)
    assert plan["quote_id"] != original["quote_id"]
    with pytest.raises(AppError) as changed:
        await agent_plan.consent(db, ctx, skill, cases, submission(plan))
    assert changed.value.code == "quote_changed"
    config = {**context.config, "quote": plan}
    run.run_config = config
    run.estimate = agent_plan.response(plan).model_dump(mode="json")
    await db.commit()
    for initial in (True, False):
        with pytest.raises(AppError) as rejected:
            await agent_plan.revalidate(db, replace(context, config=config), initial=initial)
        assert rejected.value.code == "evaluation_changed"
