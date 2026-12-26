from collections.abc import Sequence
from dataclasses import dataclass

from app.agent_runtime.skill_evaluation_tools import MAX_STEPS
from app.exceptions import AppError
from app.execution_digest import digest
from app.schemas.skill_evaluation import SkillAgentEvaluationEstimateRequest

from . import paid
from .evaluation import same_json


@dataclass(frozen=True, slots=True)
class Schedule:
    selection: str
    trials: list[dict]
    slots: list[str]
    calls: int


def changed() -> AppError:
    return AppError("evaluation_changed", "평가 조건이 바뀌었어요. 견적을 다시 확인해 주세요.", 409)


def normalized_options(data: SkillAgentEvaluationEstimateRequest) -> dict:
    normalized = {
        "case_indexes": list(data.case_indexes),
        "repeats": data.repeats,
        "baseline_comparison": data.baseline_comparison,
        "grader_model_id": data.grader_model_id,
    }
    if data.execution_role != data.grader_model_id:
        normalized["runner_model_id"] = data.execution_role
    return normalized


def build(evals: Sequence, options: dict) -> Schedule:
    try:
        request = SkillAgentEvaluationEstimateRequest.model_validate(
            {**options, "kind": "agent", "version": 2}
        )
        request.check_case_count(len(evals))
        if not same_json(normalized_options(request), options):
            raise changed()
        selected = {i: evals[i] for i in request.case_indexes}
        selection = digest(list(selected.items()))
        positive = {i for i, case in selected.items() if paid.positive(case)}
        graded = {i for i in positive if paid.has_goal(selected[i])}
    except (AppError, ValueError, TypeError, KeyError, AttributeError):
        raise changed() from None
    trials = [
        {"case_index": i, "repeat_index": repeat, "arm": arm}
        for i in selected
        for repeat in range(request.repeats)
        for arm in ("with_skill", "without_skill")
        if arm == "with_skill" or (i in positive and request.baseline_comparison)
    ]
    seed = digest([selection, options])
    trials.sort(key=lambda trial: digest([seed, trial]))
    slots = []
    calls = 0
    for trial in trials:
        key = f"{trial['case_index']}/{trial['repeat_index']}/{trial['arm']}"
        slots.extend(f"agent/{key}/{step}" for step in range(MAX_STEPS))
        calls += MAX_STEPS
        if trial["case_index"] in graded:
            slots.extend(f"grade/{key}/{attempt}" for attempt in range(2))
            calls += 1
    return Schedule(selection, trials, slots, calls)
