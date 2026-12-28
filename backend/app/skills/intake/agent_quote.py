from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import skill_evaluation_tools as tools
from app.authz.org_context import OrgContext
from app.config import settings
from app.exceptions import AppError
from app.execution_digest import digest
from app.marketplace.skill_runtime import SkillToolContext
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationSet
from app.schemas.skill_evaluation import (
    SkillAgentEvaluationRunEstimate,
    SkillAgentEvaluationSlotModel,
    SkillAgentEvaluationSlotModels,
)
from app.services.execution_contract.identity import fingerprints

from . import (
    agent_inputs,
    agent_materials,
    agent_readiness,
    agent_schedule,
    agent_workspace,
    evaluation_routes,
    evaluation_send,
    grader_child,
    paid,
)
from .agent_grade import PROMPT_VERSION as PROMPT_VERSION
from .evaluation import same_json, strip_commands
from .evidence import held, utc

RUNNER_VERSION = "moldy-agent-1"


def _limits(schedule: agent_schedule.Schedule) -> dict:
    timeout = settings.skill_agent_evaluation_run_timeout_seconds
    per_trial = min(600, timeout // len(schedule.trials))
    per_call = min(per_trial, settings.skill_evaluation_case_timeout_seconds)
    if not 1 <= timeout <= 3600 or per_call < 1:
        raise AppError("run_too_long", "평가 실행 제한 시간과 반복 횟수를 확인해 주세요.", 422)
    return {
        "timeout": timeout,
        "trial_timeout": per_trial,
        "call_timeout": per_call,
        "max_trials": len(schedule.trials),
        "max_steps": tools.MAX_STEPS,
        "max_batch": tools.MAX_BATCH,
        "max_tools": tools.MAX_TOOLS,
        "max_commands": tools.MAX_COMMANDS,
        "result_bytes": tools.MAX_RESULT_BYTES,
        "file_bytes": agent_workspace.output_limit(),
    }


async def build(
    db: AsyncSession,
    ctx: OrgContext,
    skill: Skill,
    cases: SkillEvaluationSet,
    options: dict,
    *,
    runtime_context: SkillToolContext | None = None,
    direct: bool = False,
) -> tuple[dict, agent_materials.AgentMaterials]:
    pins = await agent_readiness.policy_pins(db, ctx, skill)
    if (
        cases.skill_id != skill.id
        or cases.user_id != ctx.user_id
        or not isinstance(cases.evals, list)
        or (
            cases.generation_strategy is not None
            and not isinstance(cases.generation_strategy, dict)
        )
        or (cases.generation_strategy or {}).get("hidden")
        or not same_json(strip_commands(cases.evals), cases.evals)
    ):
        raise held()
    materials = await agent_materials.prepare_materials(
        db, ctx, skill, cases, case_indexes=options["case_indexes"], runtime_context=runtime_context
    )
    proof = materials.proof
    if not proof:
        raise held()
    sandbox = agent_readiness.sandbox_pin()
    schedule = agent_schedule.build(cases.evals, options)
    purposes = [slot.partition("/")[0] for slot in schedule.slots]
    routes = await evaluation_routes.resolve_slot_routes(
        db,
        ctx,
        grader_model_id=options["grader_model_id"],
        runner_model_id=options.get("runner_model_id"),
        has_grades="grade" in purposes,
        direct=direct,
    )
    runner = routes["agent"]
    cost = sum((Decimal(routes[purpose]["unit_usd"]) for purpose in purposes), Decimal(0))
    if not 0 < cost < Decimal("1e12"):
        raise AppError("pricing_unavailable", "평가 모델의 단가와 호출 한도를 확인해 주세요.", 409)
    plan = {
        "v": 2,
        "kind": "agent",
        "tenant": str(ctx.tenant_id),
        "org": str(ctx.org_id),
        "user": str(ctx.user_id),
        "skill_id": str(skill.id),
        "skill": proof.plan(),
        "inspection_expires": proof.expires_at.isoformat(),
        "hold_state": proof.hold_state,
        "content_hash": skill.content_hash,
        "set": str(cases.id),
        "cases": digest(cases.evals),
        "selection": schedule.selection,
        "negative_indexes": [
            i for i in options["case_indexes"] if not paid.positive(cases.evals[i])
        ],
        "set_version": digest(
            [cases.source_kind, cases.expectations_schema_version, cases.generation_strategy]
        ),
        "options": options,
        "trials": schedule.trials,
        "slots": schedule.slots,
        "calls": schedule.calls,
        "maximum": len(schedule.slots),
        "slot_routes": routes,
        "provider": runner["provider"],
        "model": runner["model_name"],
        "rates": digest({key: route["price_version"] for key, route in routes.items()}),
        "cost": format(cost, ".8f"),
        "tokens_in": sum(routes[key]["input_limit"] for key in purposes),
        "tokens_out": sum(routes[key]["output_limit"] for key in purposes),
        "runner_version": RUNNER_VERSION,
        "prompt": PROMPT_VERSION,
        "tool_version": agent_inputs.check(
            skill, routes, [cases.evals[i] for i in options["case_indexes"]]
        ),
        "grader_version": grader_child.MANIFEST_SHA256,
        "sandbox": sandbox,
        **materials.plan(),
        **pins,
        **_limits(schedule),
    }
    return plan, materials


def signed(base: dict, expires: datetime, path: str) -> dict:
    if path not in evaluation_send.PATHS:
        raise agent_schedule.changed()
    plan = {**base, "expires": utc(expires).isoformat(), "send_path": path}
    plan["quote_id"] = next(iter(fingerprints(plan).values()))
    return plan


def response(plan: dict) -> SkillAgentEvaluationRunEstimate:
    options = plan["options"]
    models = {
        key: SkillAgentEvaluationSlotModel(
            provider=route["provider"], model_name=route["model_name"]
        )
        for key, route in plan["slot_routes"].items()
    }
    return SkillAgentEvaluationRunEstimate(
        case_count=len(options["case_indexes"]),
        case_indexes=options["case_indexes"],
        model_call_count=plan["calls"],
        max_trials=plan["max_trials"],
        max_model_calls=plan["maximum"],
        estimated_seconds=plan["calls"] * paid.ESTIMATED_SECONDS_PER_CALL,
        timeout_seconds=plan["timeout"],
        trial_timeout_seconds=plan["trial_timeout"],
        call_timeout_seconds=plan["call_timeout"],
        estimated_tokens_in=plan["tokens_in"],
        estimated_tokens_out=plan["tokens_out"],
        estimated_cost_usd=float(plan["cost"]),
        maximum_usd=plan["cost"],
        runner_model=plan["model"],
        provider=plan["provider"],
        slot_models=SkillAgentEvaluationSlotModels(
            agent=models["agent"], grade=models.get("grade")
        ),
        uses_baseline_comparison=any(t["arm"] == "without_skill" for t in plan["trials"]),
        quote_id=plan["quote_id"],
        expires_at=datetime.fromisoformat(plan["expires"]),
        rate_version=plan["rates"],
        revision_id=plan["skill"]["inspection"]["skill_revision_id"],
    )
