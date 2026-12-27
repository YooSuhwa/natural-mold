from datetime import UTC, datetime

from app.agent_runtime import evaluation_sandbox_policy, skill_sandbox
from app.models.skill_evaluation import SkillEvaluationRun
from app.schemas.skill_evaluation import (
    SkillAgentEvaluationEstimateRequest,
    SkillAgentEvaluationRunCreateRequest,
)
from app.services.skill_evaluation_worker_state import build_context
from app.skills.intake import agent_plan, paid, rule_grader
from tests.skill_intake.test_agent_materials import BUNDLE, INPUT, SECRET, install
from tests.skill_intake.test_evaluation_routes import register

START = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)


def options(**extra):
    return SkillAgentEvaluationEstimateRequest.model_validate(
        {"kind": "agent", "version": 2, "case_indexes": [7, 2], **extra}
    )


def submission(plan, **extra):
    return SkillAgentEvaluationRunCreateRequest.model_validate(
        {
            "kind": "agent",
            "version": 2,
            **plan["options"],
            "quote_id": plan["quote_id"],
            "expires_at": plan["expires"],
            "budget_usd": plan["cost"],
            "paid_consent": True,
            "command_consent": True,
            "external_consent": True,
            **extra,
        }
    )


async def scenario(db, client, monkeypatch, tmp_path, **model):
    ctx, skill, cases = await install(db, client, monkeypatch, tmp_path, BUNDLE)
    cases.evals = [
        {"input": f"실행용 과제 {i}", "expected": SECRET, "files": [INPUT]} for i in range(8)
    ]
    await register(db, **model)

    async def ready(scripts):
        assert not db.in_transaction(), "샌드박스 상태를 조회하기 전에 트랜잭션을 닫아야 합니다."
        assert "scripts/sum.py" in scripts
        return

    async def available():
        assert not db.in_transaction(), "채점기를 호출하기 전에 트랜잭션을 닫아야 합니다."
        return True

    monkeypatch.setattr(agent_plan, "now", lambda: START)
    monkeypatch.setattr(evaluation_sandbox_policy, "evaluation_sandbox_enabled", lambda: True)
    monkeypatch.setattr(skill_sandbox, "evaluation_sandbox_reason", ready)
    monkeypatch.setattr(rule_grader, "grader_available", available)
    monkeypatch.setattr(rule_grader, "grader_configured", lambda: True)
    return ctx, skill, cases


async def running(db, ctx, skill, cases, **extra):
    plan = await agent_plan.estimate(db, ctx, skill, cases, options(**extra))
    await agent_plan.preflight(db, ctx, skill)
    await db.refresh(cases, with_for_update=True)
    config = await agent_plan.consent(db, ctx, skill, cases, submission(plan))
    run = SkillEvaluationRun(
        user_id=ctx.user_id,
        skill_id=skill.id,
        evaluation_set_id=cases.id,
        kind="agent",
        status="running",
        runner_version="moldy-agent-1",
        grader_prompt_version="independent-5",
        eval_schema_version=2,
        runner_model=plan["model"],
        skill_version=skill.version,
        skill_content_hash=skill.content_hash,
        started_at=START.replace(tzinfo=None),
        run_config={**config, "pins": paid.pins(skill, cases)},
        estimate=agent_plan.response(plan).model_dump(mode="json"),
    )
    db.add(run)
    await db.commit()
    context = await build_context(db, run)
    await db.commit()
    return run, context
