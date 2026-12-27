import pytest

from app.exceptions import AppError
from app.schemas.skill_evaluation import SkillAgentEvaluationEstimateRequest
from app.skills.intake.agent_schedule import build, normalized_options

GOAL = {"input": "과제", "expected": "조건 충족"}
CHECK = {"input": "과제", "checks": [{"type": "output_contains", "text": "내용"}]}
NEGATIVE = {"input": "다른 요청", "metadata": {"expected_skill": None}, "expected": "무시"}


def selection(indexes, **options):
    request = SkillAgentEvaluationEstimateRequest.model_validate(
        {"kind": "agent", "version": 2, "case_indexes": indexes, **options}
    )
    return normalized_options(request)


@pytest.mark.parametrize(
    ("cases", "repeat", "compare", "trials", "calls", "maximum"),
    [
        ([GOAL, GOAL], 1, True, 4, 44, 48),
        ([GOAL] * 3, 1, True, 6, 66, 72),
        ([GOAL, CHECK, NEGATIVE], 1, True, 5, 52, 54),
        ([GOAL, CHECK, NEGATIVE], 3, False, 9, 93, 96),
        ([NEGATIVE], 2, True, 2, 20, 20),
        ([GOAL] * 5, 3, True, 30, 330, 360),
    ],
)
def test_steps_and_grading_in_each_arm(cases, repeat, compare, trials, calls, maximum):
    options = selection(list(range(len(cases))), repeats=repeat, baseline_comparison=compare)
    plan = build(cases, options)
    assert (len(plan.trials), plan.calls, len(plan.slots)) == (trials, calls, maximum)
    assert len(set(plan.slots)) == maximum
    for trial in plan.trials:
        index = trial["case_index"]
        prefix = f"{index}/{trial['repeat_index']}/{trial['arm']}"
        if cases[index] is NEGATIVE or not compare:
            assert trial["arm"] == "with_skill"
        assert all(f"agent/{prefix}/{i}" in plan.slots for i in range(10))
        if cases[index] is GOAL:
            assert all(f"grade/{prefix}/{i}" in plan.slots for i in range(2))
        else:
            assert not any(slot.startswith(f"grade/{prefix}/") for slot in plan.slots)


def test_original_indexes_are_stable_for_recomputation():
    cases = [GOAL] * 8
    plan = build(cases, selection([7, 2], repeats=3))
    assert plan == build(cases, selection([2, 7], repeats=3))
    assert "agent/2/2/without_skill/9" in plan.slots
    assert "grade/7/2/with_skill/1" in plan.slots
    assert {trial["case_index"] for trial in plan.trials} == {2, 7}
    assert [trial["case_index"] for trial in plan.trials] != [2] * 6 + [7] * 6
    other = [{"input": "평가하지 않는 과제"}, *cases[1:]]
    assert plan == build(other, selection([2, 7], repeats=3))


@pytest.mark.parametrize(
    "mutation",
    [
        {"case_indexes": [1]},
        {"case_indexes": [False]},
        {"case_indexes": [0, 0]},
        {"repeats": 4},
        {"baseline_comparison": 1},
        {"runner_model_id": "text_primary"},
        {"grader_model_id": "invalid"},
        {"kind": "answer"},
    ],
)
def test_persisted_options_must_be_canonical(mutation):
    with pytest.raises(AppError) as refused:
        build([GOAL], {**selection([0]), **mutation})
    assert refused.value.code == "evaluation_changed"
