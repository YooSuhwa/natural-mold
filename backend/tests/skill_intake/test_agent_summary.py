import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.marketplace.skill_runtime import SkillToolContext
from app.models.skill_evaluation import SkillEvaluationRun, SkillEvaluationSet
from app.services.skill_evaluation_worker_types import SkillEvaluationContext
from app.skills.intake import agent_summary
from app.skills.intake.agent_summary import build_recovered_result, build_result
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.skill_intake.test_agent_evaluation_api import PRIVATE, _path, _run, _trial
from tests.test_skill_evaluations_api import _create_skill


def _context(tmp_path, *, indexes=(2, 7), negative=(), repeats=1, compare=True, run=None):
    planned = [
        {"case_index": i, "repeat_index": n, "arm": arm}
        for i in indexes
        for n in range(repeats)
        for arm in (
            ("with_skill", "without_skill") if compare and i not in negative else ("with_skill",)
        )
    ]
    plan = {
        "kind": "agent",
        "negative_indexes": list(negative),
        "options": {
            "case_indexes": list(indexes),
            "repeats": repeats,
            "baseline_comparison": compare,
        },
        "trials": planned,
        "max_trials": len(planned),
        "model": "example-model",
        "runner_version": "moldy-agent-1",
        "prompt": "independent-5",
        "slots": [
            f"{purpose}/{item['case_index']}/{item['repeat_index']}/{item['arm']}/{number}"
            for item in planned
            for purpose, limit in (("agent", 10), ("grade", 2))
            for number in range(limit)
        ],
    }
    scope = unit_context(TEST_USER_ID)
    return SkillEvaluationContext(
        run_id=run.id if run is not None else uuid4(),
        skill_id=run.skill_id if run is not None else uuid4(),
        evaluation_set_id=run.evaluation_set_id if run is not None else uuid4(),
        skill_version="1.4",
        skill_content_hash="a" * 64,
        runtime_context=SkillToolContext("test", tmp_path, tmp_path, tenant_id=scope.tenant_id),
        organization=scope,
        evals=[
            {
                "input": PRIVATE,
                "expected": PRIVATE,
                **({"metadata": {"expected_skill": None}} if i in negative else {}),
            }
            for i in range(max(indexes) + 1)
        ],
        config={"v": 2, "quote": plan},
    )


def _row(context, **values):
    return _trial(SimpleNamespace(id=context.run_id), **values)


def _fixture(context):
    data = json.loads((Path(__file__).parent / "fixtures/agent_summary.json").read_text())
    trials = []
    for row in data["trials"]:
        for key in ("created_at", "completed_at"):
            row[key] = datetime.fromisoformat(row[key]).replace(tzinfo=None)
        row["cost_usd"] = Decimal(row["cost_usd"])
        trials.append(_row(context, **row))
    events = [
        {
            **entry,
            "attempt_id": str(uuid4()),
            "event_id": str(uuid4()),
            "private": PRIVATE,
            "tokens_measured": True,
        }
        for entry in data["verification_inputs"]
    ]
    return trials, events, data["expected"]


def test_four_trials_match_the_call_ledger_and_exclude_grading_from_duration(tmp_path):
    context = _context(tmp_path)
    trials, events, expected = _fixture(context)
    result = build_result(context, list(reversed(trials)), events)
    assert result.runner_model == "example-model" and result.runner_version == "moldy-agent-1"
    assert result.grader_prompt_version == "independent-5" and result.eval_schema_version == 2
    assert result.case_results == expected["case_results"]
    assert result.usage and result.usage["exact_cost_usd"] == "0.17745000"
    for key in ("summary", "benchmark", "usage"):
        actual = getattr(result, key)
        assert {k: actual[k] for k in expected[key]} == expected[key]
    assert sum(event["slot"].startswith("agent/") for event in events) == 7
    assert sum(event["slot"].startswith("grade/") for event in events) == 4
    for trial in trials:
        marker = f"/{trial.case_index}/{trial.repeat_index}/{trial.arm}/"
        calls = [event for event in events if marker in event["slot"]]
        assert len(calls) == trial.model_calls
        assert sum(Decimal(event["cost_usd"]) for event in calls) == trial.cost_usd
        assert sum(event["tokens_in"] for event in calls) == trial.tokens_in
        assert sum(event["tokens_out"] for event in calls) == trial.tokens_out
    elapsed = datetime.fromisoformat(expected["completed_at"]) - datetime.fromisoformat(
        expected["started_at"]
    )
    grading_ms = sum(
        (row.completed_at - row.created_at).total_seconds() * 1000 - row.duration_ms
        for row in trials
    )
    transition_ms = sum(
        (nxt.created_at - prev.completed_at).total_seconds() * 1000
        for prev, nxt in zip(trials, trials[1:], strict=False)
    )
    assert (result.summary["duration_ms"], grading_ms, transition_ms) == (97000, 8000, 1000)
    assert elapsed.total_seconds() == 106
    assert build_result(context, trials, []).usage == result.usage
    assert build_result(context, trials, [*events, events[0]]).usage == result.usage
    assert PRIVATE not in str(result) and "slot" not in str(result)
    for trial in trials:
        trial.model_calls = trial.tokens_in = trial.tokens_out = trial.cost_usd = None
    assert build_result(context, trials, events).usage == result.usage


@pytest.mark.parametrize("unmeasured", [True, False])
async def test_agent_result_survives_storage_and_public_history(client, db, tmp_path, unmeasured):
    skill = await _create_skill(db, tmp_path)
    saved = SkillEvaluationSet(
        user_id=TEST_USER_ID,
        skill_id=skill.id,
        name="원본 번호",
        evals=[{"input": PRIVATE} for _ in range(8)],
    )
    db.add(saved)
    await db.commit()
    run = await _run(db, saved)
    context = _context(tmp_path, run=run)
    trials, events, expected = _fixture(context)
    if unmeasured:
        for row in trials:
            row.status = "unmeasured"
            row.reason_code = "grader_error"
            row.passed = None
    db.add_all(trials)
    result = build_result(context, trials, events)
    run.run_config = context.config
    run.summary = dict(result.summary)
    run.benchmark = dict(result.benchmark)
    run.case_results = list(result.case_results)
    run.usage = result.usage
    await db.commit()
    response = await client.get(f"{_path(saved)}/runs?kind=agent")
    assert response.status_code == 200, response.text
    assert PRIVATE not in response.text and "verification_inputs" not in response.text
    (item,) = response.json()
    assert item["status"] == "completed"
    assert item["completed_trials"] == item["max_trials"] == 4
    assert item["usage"]["exact_cost_usd"] == "0.17745000"
    assert item["summary"]["duration_ms"] == 97000
    if unmeasured:
        assert item["reason_code"] == "grader_error" and item["unmeasured_trials"] == 4
        assert item["summary"]["pass_rate"] is None
        assert item["summary"]["passed_count"] == item["summary"]["failed_count"] == 0
        assert item["benchmark"]["valid"] == 0 and item["benchmark"]["missing"] == 2
    else:
        for key in ("summary", "benchmark", "usage"):
            assert {k: item[key][k] for k in expected[key]} == expected[key]
        assert item["case_results"] == expected["case_results"]


def test_one_incomplete_repeat_loses_a_pair_but_not_individual_results(tmp_path):
    context = _context(tmp_path, indexes=(7, 2, 5), negative=(5,), repeats=2)
    trials = [
        _row(context, **item, passed=item["arm"] == "with_skill")
        for item in context.config["quote"]["trials"]
    ]
    for trial in trials:
        if trial.case_index == 7 and trial.repeat_index == 1 and trial.arm == "without_skill":
            trial.status, trial.passed, trial.reason_code = "unmeasured", None, "no_criteria"
        if trial.case_index == 5 and trial.repeat_index == 0:
            trial.status, trial.passed, trial.reason_code = "failed", False, "step_limit"
    result = build_result(context, trials, [])
    assert result.summary["passed_count"] == 5 and result.summary["failed_count"] == 1
    assert result.summary["pass_rate"] == 5 / 6
    assert result.summary["without_skill"] == {"passed_count": 0, "failed_count": 3, "pass_rate": 0}
    assert result.benchmark["requested"] == 2 and result.benchmark["valid"] == 1
    assert result.benchmark["missing"] == 1 and result.benchmark["negative_count"] == 1
    assert result.benchmark["with_rate"] == 1 and result.benchmark["without_rate"] == 0
    assert result.benchmark["status"] == "insufficient"
    assert [case["case_index"] for case in result.case_results] == [2, 5, 7]
    assert result.case_results[1] == {
        "case_index": 5,
        "with_skill_pass_rate": 0.5,
        "without_skill_pass_rate": None,
    }


def test_five_cases_across_three_repeats_are_still_five_insufficient_pairs(tmp_path):
    context = _context(tmp_path, indexes=(0, 1, 2, 3, 4), repeats=3)
    trials = [
        _row(context, **item, passed=item["arm"] == "with_skill")
        for item in context.config["quote"]["trials"]
    ]
    result = build_result(context, trials, [])
    assert result.summary["passed_count"] == 15 and result.summary["failed_count"] == 0
    assert result.benchmark["valid"] == result.benchmark["requested"] == 5
    assert result.benchmark["status"] == "insufficient" and result.benchmark["lift"] == 1


@pytest.mark.parametrize(
    "reason",
    [
        "cancelled",
        "run_timeout",
        "evaluation_interrupted",
        "evaluation_changed",
        "provider_unknown",
    ],
)
def test_interruption_keeps_earlier_verdicts_and_only_known_charges(tmp_path, reason):
    context = _context(tmp_path)
    trials, events, _ = _fixture(context)
    rows = trials[:2]
    rows[1].status, rows[1].passed, rows[1].reason_code = "unmeasured", None, reason
    unknown = None if reason == "run_timeout" else 0
    incoming = [
        *events[:4],
        {
            **events[4],
            "tokens_measured": False,
            "cost_usd": None,
            "tokens_in": unknown,
            "tokens_out": unknown,
        },
    ]
    rows[1].model_calls = 1
    result = build_result(context, rows, incoming, reason_code=reason)
    assert result.summary["reason_code"] == reason
    assert result.summary["case_count"] == 1
    assert result.summary["passed_count"] == 1 and result.summary["failed_count"] == 0
    assert result.summary["pass_rate"] == 1
    assert result.case_results == [
        {"case_index": 2, "with_skill_pass_rate": 1, "without_skill_pass_rate": None}
    ]
    assert result.benchmark["valid"] == 0 and result.benchmark["missing"] == 2
    assert result.usage and result.usage["model_calls"] == 5
    assert not result.usage["tokens_measured"] and result.usage["tokens_in"] is None
    assert result.usage["exact_cost_usd"] is None and result.usage["cost_usd"] is None
    assert result.usage["known_cost_usd"] == 0.069
    assert result.usage["known_tokens_in"] == 17000 and result.usage["known_tokens_out"] == 1200
    assert result.usage["measurement_state"] == "partial"


def test_single_arm_does_not_fabricate_zeros_or_accept_unselected_trials(tmp_path):
    context = _context(tmp_path, indexes=(2,), compare=False)
    current = _row(context, duration_ms=0, tokens_in=0, tokens_out=0, cost_usd=Decimal(0))
    ignored = [
        _row(context, arm="without_skill"),
        _row(context, case_index=7),
        _row(context, run_id=uuid4()),
        _row(context, user_id=uuid4()),
        _row(context, org_id=uuid4()),
        _row(context, tenant_id=uuid4()),
    ]
    result = build_result(context, [current, *ignored], [])
    assert result.summary["passed_count"] == 1 and result.summary["duration_ms"] == 0
    assert "without_skill" not in result.summary
    assert result.benchmark["requested"] == 0 and "lift" not in result.benchmark
    assert result.usage and result.usage["exact_cost_usd"] == "0.00000000"
    assert result.usage["tokens_measured"] and result.usage["tokens_in"] == 0
    assert result.usage["model_calls"] == 1
    empty = build_result(context, [], [], reason_code=PRIVATE)
    assert empty.summary["pass_rate"] is None and empty.case_results == []
    assert empty.usage is None and PRIVATE not in str(empty)


@pytest.mark.parametrize("compare", [True, False])
def test_recovery_needs_only_the_approved_plan_and_retained_trial_metrics(tmp_path, compare):
    context = _context(tmp_path, indexes=(2, 7, 5), negative=(5,), compare=compare)
    scope = unit_context(TEST_USER_ID)
    context.config["quote"].update(tenant=str(scope.tenant_id), org=str(scope.org_id))
    run = SkillEvaluationRun(id=context.run_id, user_id=TEST_USER_ID, run_config=context.config)
    first = _row(context, cost_usd=Decimal("0.00000001"))
    last = _row(context, case_index=5, status="failed", passed=False, reason_code="unsafe")
    end = _row(
        context,
        case_index=7,
        status="unmeasured",
        reason_code="evaluation_interrupted",
        passed=None,
        model_calls=None,
        tokens_in=None,
        tokens_out=None,
        cost_usd=None,
        duration_ms=None,
    )
    rows = [first, last, end, _row(context, org_id=uuid4(), passed=False)]
    result = build_recovered_result(run, rows, reason_code="evaluation_interrupted")
    assert result == build_result(context, rows, [], reason_code="evaluation_interrupted")
    assert result.summary["pass_rate"] == 0.5 and "duration_ms" not in result.summary
    assert result.benchmark["negative_count"] == 1
    assert result.benchmark["requested"] == (2 if compare else 0)
    assert result.usage and result.usage["known_model_calls"] == 2
    assert result.usage["known_cost_usd"] == 0.00000001 and result.usage["cost_usd"] is None
    assert result.usage["model_calls"] is None
    assert result.summary["reason_code"] == "evaluation_interrupted"
    assert PRIVATE not in str(result)


def test_minimal_saved_plan_can_close_without_reopening_the_evaluation_set(tmp_path):
    context = _context(tmp_path)
    run = SkillEvaluationRun(
        id=context.run_id, user_id=TEST_USER_ID, run_config={"v": 2, "quote": {"kind": "agent"}}
    )
    rows = [_row(context, cost_usd=Decimal("0.03")), _row(context, tenant_id=uuid4(), passed=False)]
    result = build_recovered_result(
        run, rows, reason_code="cancelled", ctx=unit_context(TEST_USER_ID)
    )
    assert result.summary["passed_count"] == 1 and result.summary["reason_code"] == "cancelled"
    assert result.benchmark["negative_count"] is None and result.benchmark["valid"] == 0
    assert result.usage and result.usage["exact_cost_usd"] == "0.03000000"


def test_conflicting_receipts_and_unapproved_slots_do_not_inflate_totals(tmp_path):
    context = _context(tmp_path)
    trials, events, _ = _fixture(context)
    calls = [
        *events,
        {**events[0], "cost_usd": "5.00000000"},
        {**events[0], "slot": "grade/2/0/with_skill/99"},
        {**events[0], "slot": "grade/3/0/with_skill/1"},
    ]
    result = build_result(context, trials, calls)
    assert result.usage and result.usage["model_calls"] == 11
    assert result.usage["exact_cost_usd"] is None and result.usage["tokens_in"] is None
    assert result.usage["known_cost_usd"] == float(
        Decimal("0.17745000") - Decimal(events[0]["cost_usd"])
    )
    assert result.usage["measurement_state"] == "partial"


@pytest.mark.parametrize(
    "damage",
    [
        {"trials": [{"arm": []}]},
        {"trials": None},
        {"slots": [{}]},
        {"options": []},
        {"options": {"case_indexes": [2, 7], "repeats": -1, "baseline_comparison": True}},
        {"options": {"case_indexes": [2, 7], "repeats": True, "baseline_comparison": True}},
        {"negative_indexes": 5},
        {"options": {"case_indexes": [2, 7], "repeats": 1_000, "baseline_comparison": True}},
    ],
)
def test_damaged_approval_only_allows_closing_from_saved_metrics(tmp_path, damage):
    context = _context(tmp_path)
    trials, events, _ = _fixture(context)
    context.config["quote"].update(model=PRIVATE, **damage)
    run = SkillEvaluationRun(id=context.run_id, user_id=TEST_USER_ID, run_config=context.config)
    with pytest.raises(ValueError, match="evaluation_changed"):
        build_result(context, trials, events)
    recovered = build_recovered_result(
        run, trials[:1], reason_code="evaluation_changed", ctx=unit_context(TEST_USER_ID)
    )
    stopped = build_result(context, trials[:1], events, reason_code="evaluation_changed")
    assert recovered == stopped and PRIVATE not in str(stopped)
    assert stopped.summary["reason_code"] == "evaluation_changed"
    assert stopped.summary["passed_count"] == 1 and stopped.summary["failed_count"] == 0
    assert stopped.benchmark["requested"] == 0 and stopped.benchmark["negative_count"] is None
    assert stopped.usage and stopped.usage["exact_cost_usd"] == "0.06900000"
    assert stopped.usage["model_calls"] == 4


@pytest.mark.parametrize("trim_slots", [False, True])
def test_truncated_plan_preserves_both_arms_without_claiming_complete_pairs(tmp_path, trim_slots):
    context = _context(tmp_path)
    trials, events, _ = _fixture(context)
    context.config["quote"]["trials"].pop()
    if trim_slots:
        del context.config["quote"]["slots"][-12:]
    stopped = build_result(context, trials, events, reason_code="evaluation_interrupted")
    assert stopped.usage and stopped.usage["exact_cost_usd"] == "0.17745000"
    assert stopped.summary["without_skill"] == {
        "passed_count": 0,
        "failed_count": 2,
        "pass_rate": 0,
    }
    assert stopped.benchmark["valid"] == 0 and "lift" not in stopped.benchmark


def test_recovery_preserves_verified_calls_when_one_charge_is_unknown(tmp_path):
    context = _context(tmp_path)
    trials, events, _ = _fixture(context)
    run = SkillEvaluationRun(id=context.run_id, user_id=TEST_USER_ID, run_config=context.config)
    for event in events:
        event.pop("tokens_measured")
    events[5].update(cost_usd=None, tokens_in=None, tokens_out=None)
    events.append({**events[0], "slot": "agent/2/0/with_skill/10"})
    first, second = trials[:2]
    for row in (first, second):
        row.model_calls = row.tokens_in = row.tokens_out = row.cost_usd = None
    assert agent_summary.usage_for_trial(first, events) == (4, 17000, 1200, Decimal("0.06900000"))
    assert agent_summary.usage_for_trial(second, events) == (2, None, None, None)
    recovered = build_recovered_result(
        run,
        [first, second],
        reason_code="evaluation_interrupted",
        ctx=unit_context(TEST_USER_ID),
        events=events,
    )
    assert recovered.usage and recovered.usage["model_calls"] == 6
    assert recovered.usage["cost_usd"] is None
    assert recovered.usage["known_cost_usd"] == float(
        sum(Decimal(e["cost_usd"]) for e in events[:5])
    )
    assert recovered.usage["known_tokens_in"] == sum(e["tokens_in"] for e in events[:5])
    assert recovered.usage["known_tokens_out"] == sum(e["tokens_out"] for e in events[:5])
    assert PRIVATE not in str(recovered)
