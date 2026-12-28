from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationSet as EvaluationSet
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.services.skill_feedback_service import SkillFeedbackInvalid, upsert_case_feedback
from app.skills.intake import evaluation_trials
from tests.authz.skill_route_testkit import (
    _enforce,
    use_authz_fixture,  # noqa: F401
)
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, make_user
from tests.test_skill_evaluations_api import _create_skill

NOW = datetime(2026, 12, 26, 8, 0, tzinfo=UTC).replace(tzinfo=None)
OPTIONS = {
    "case_indexes": [2, 7],
    "repeats": 1,
    "baseline_comparison": True,
    "grader_model_id": "text_primary",
}
AGENT = {"version": 2, "kind": "agent", **OPTIONS}
PRIVATE = "private-reason-marker"


@pytest.fixture
async def saved(db, tmp_path, monkeypatch):
    monkeypatch.setattr(evaluation_trials, "utc_now_naive", lambda: NOW)
    skill = await _create_skill(db, tmp_path)
    cases = EvaluationSet(
        user_id=TEST_USER_ID,
        skill_id=skill.id,
        name="모의 과제",
        evals=[{"input": f"과제 {i}"} for i in range(8)],
    )
    db.add(cases)
    await db.commit()
    return cases


def _path(saved):
    return f"/api/skills/{saved.skill_id}/evaluations/{saved.id}"


async def _run(db, saved, *, kind="agent", status="completed", **values):
    completed = status in {"completed", "cancelled", "failed"}
    options = {
        "user_id": TEST_USER_ID,
        "skill_id": saved.skill_id,
        "evaluation_set_id": saved.id,
        "skill_version": "1.0",
        "kind": kind,
        "status": status,
        "eval_schema_version": 2,
        "grader_prompt_version": "independent-5",
        "run_config": {"v": 2, "quote": {"kind": kind, "options": OPTIONS, "max_trials": 4}},
        "estimate": {"max_trials": 4},
        "case_results": [{"case_index": 2}, {"case_index": 7}] if completed else None,
        "summary": {"case_count": 2, "pass_rate": 0.5} if completed else None,
        "created_at": NOW - timedelta(minutes=1),
        "updated_at": NOW - timedelta(seconds=40),
        "completed_at": NOW if completed else None,
    }
    run = Run(**{**options, **values})
    db.add(run)
    await db.commit()
    return run


def _trial(run, **values):
    ctx = unit_context(TEST_USER_ID)
    fields = {
        "run_id": run.id,
        "tenant_id": ctx.tenant_id,
        "org_id": ctx.org_id,
        "user_id": ctx.user_id,
        "case_index": 2,
        "repeat_index": 0,
        "arm": "with_skill",
        "status": "completed",
        "passed": True,
        "scores": {
            "skill_execution": 1,
            "skill_efficiency": 0.5,
            "security": 1,
            "security_passed": True,
            "goal_met": 1,
            "details": PRIVATE,
        },
        "checks": [{"check_index": 0, "passed": True, "applicable": True, "detail": PRIVATE}],
        "grade": {"goal_met": 1, "criteria": {}, "reason": PRIVATE},
        "record": {"schema_version": "ATIF-v1.2", "steps": [{"message": PRIVATE}]},
        "files": [{"name": PRIVATE, "size_bytes": 5, "sha256": "a" * 64}],
        "created_at": NOW - timedelta(seconds=35),
        "completed_at": NOW - timedelta(seconds=30),
        "cost_usd": Decimal("0.00000000"),
        "tokens_in": 200,
        "tokens_out": 4,
        "model_calls": 1,
        "command_count": 1,
        "duration_ms": 102,
    }
    return Trial(**{**fields, **values})


async def test_answer_statistics_badges_and_history_ignore_newer_agent_runs(client, db, saved):
    root = _path(saved).rsplit("/", 1)[0]
    answer = await _run(
        db, saved, kind="answer", created_at=NOW - timedelta(days=1), summary={"pass_rate": 1}
    )
    only_answer = (await client.get(_path(saved))).json()
    assert only_answer == (await client.get(root)).json()[0]
    assert only_answer["latest_run"]["id"] == str(answer.id)
    assert only_answer["latest_agent_run"] is None
    before = (await client.get(f"/api/skills/{saved.skill_id}")).json()
    stats = (await client.get(f"{root}/version-stats")).json()
    agent = await _run(db, saved)
    after = (await client.get(f"/api/skills/{saved.skill_id}")).json()
    assert before["latest_evaluation_summary"]["latest_run_id"] == str(answer.id)
    assert after["latest_evaluation_summary"] == before["latest_evaluation_summary"]
    assert after["health"] == before["health"]
    assert (await client.get(f"{root}/version-stats")).json() == stats
    for path in ("runs", "runs?kind=answer"):
        assert [r["id"] for r in (await client.get(f"{_path(saved)}/{path}")).json()] == [
            str(answer.id)
        ]
    detail = (await client.get(_path(saved))).json()
    assert detail["latest_run"]["id"] == str(answer.id)
    assert detail["latest_agent_run"]["id"] == str(agent.id)
    assert detail == (await client.get(root)).json()[0]


async def test_agent_progress_uses_selected_plan_and_latest_trial_event(client, db, saved):
    run = await _run(db, saved, status="running")
    db.add_all(
        [
            _trial(run),
            _trial(run, case_index=7, status="unmeasured", passed=None, reason_code="grader_error"),
            _trial(
                run, arm="without_skill", status="failed", passed=False, reason_code="step_limit"
            ),
            _trial(
                run,
                case_index=7,
                arm="without_skill",
                status="running",
                completed_at=None,
                created_at=NOW,
                record=None,
                grade=None,
                files=None,
                passed=None,
                cost_usd=None,
            ),
        ]
    )
    await db.commit()
    detail = (await client.get(_path(saved))).json()
    assert detail["latest_run"] is None
    [agent] = (await client.get(f"{_path(saved)}/runs?kind=agent")).json()
    assert detail["latest_agent_run"] == agent
    assert agent["kind"] == "agent"
    assert agent["case_indexes"] == [2, 7]
    assert agent["max_trials"] == 4
    assert agent["completed_trials"] == 3
    assert agent["unmeasured_trials"] == 1
    assert agent["updated_at"] == NOW.isoformat() + "Z"
    assert "run_config" not in agent and "estimate" not in agent
    assert PRIVATE not in str(detail)


async def test_trials_disclose_summaries_only_until_editor_opens_one(client, db, saved):
    run = await _run(db, saved)
    trial = _trial(run)
    second = _trial(
        run,
        case_index=7,
        record=None,
        grade=None,
        files=None,
        cost_usd=None,
        tokens_in=None,
        scores=None,
        checks=None,
        status="unmeasured",
        reason_code="sandbox_error",
        passed=None,
    )
    db.add_all([trial, second])
    await db.commit()
    path = f"{_path(saved)}/runs/{run.id}/trials"
    response = await client.get(path)
    assert response.status_code == 200, response.text
    items = {item["id"]: item for item in response.json()}
    public = items[str(trial.id)]
    assert PRIVATE not in response.text
    assert not {"record", "grade", "files"} & public.keys()
    assert public["scores"] == {"skill_execution": 1, "skill_efficiency": 0.5, "security": 1}
    assert public["goal_met"] == 1
    assert public["checks"] == [{"check_index": 0, "applicable": True, "passed": True}]
    assert public["cost_usd"] == "0.00000000"
    assert public["record_status"] == "available"
    assert public["completed_at"].endswith("Z")
    unavailable = items[str(second.id)]
    assert unavailable["record_status"] == "unavailable"
    assert unavailable["tokens_in"] is None and unavailable["cost_usd"] is None
    assert unavailable["goal_met"] is None
    missing_record = await client.get(f"{path}/{second.id}")
    assert missing_record.status_code == 200
    assert "no-store" in missing_record.headers["cache-control"]
    payload = missing_record.json()
    assert payload["record_status"] == "unavailable"
    assert payload["record"] is None and payload["files"] is None and payload["grade"] is None
    detail = await client.get(f"{path}/{trial.id}")
    assert detail.status_code == 200, detail.text
    assert "no-store" in detail.headers["cache-control"]
    data = detail.json()
    assert trial.record is not None
    assert data["record"]["steps"] == trial.record["steps"]
    assert data["grade"]["reason"] == PRIVATE and data["files"] == trial.files
    assert {k: data[k] for k in public} == public


@pytest.mark.parametrize("expired", ["time", "delayed", "swept"])
async def test_expiry_hides_payload_at_boundary_even_before_cleanup(
    client, db, saved, expired, monkeypatch
):
    run = await _run(db, saved)
    trial = _trial(run)
    db.add(trial)
    await db.commit()
    path = f"{_path(saved)}/runs/{run.id}/trials"
    monkeypatch.setattr(
        evaluation_trials,
        "utc_now_naive",
        lambda: NOW + timedelta(days=30) - timedelta(microseconds=1),
    )
    assert (await client.get(f"{path}/{trial.id}")).json()["record_status"] == "available"
    if expired in ("time", "delayed"):
        age = timedelta(days=30 if expired == "time" else 45)
        monkeypatch.setattr(evaluation_trials, "utc_now_naive", lambda: NOW + age)
        assert (await db.scalar(select(Trial.record).where(Trial.id == trial.id))) is not None
    else:
        assert run.run_config is not None
        run.run_config = {**run.run_config, "payload_expired": True}
        await db.commit()
    response = await client.get(f"{path}/{trial.id}")
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    detail = response.json()
    for result in ((await client.get(path)).json()[0], detail):
        assert result["record_status"] == "expired"
        assert result["scores"]["skill_execution"] == 1 and result["goal_met"] == 1
        assert PRIVATE not in str(result)
    assert detail["record"] is None and detail["files"] is None and detail["grade"] is None


async def test_trial_and_reason_details_require_edit_and_same_parent(client, db, saved, use_authz):
    run = await _run(db, saved)
    answer = await _run(db, saved, kind="answer")
    other = await _run(db, saved)
    trial = _trial(run)
    db.add(trial)
    await db.commit()
    path = f"{_path(saved)}/runs"
    obj = f"skill:{saved.skill_id}"
    use_authz.append(_enforce(("can_use", obj), ("can_view", obj)))
    assert (await client.get(f"{path}/{run.id}/trials")).status_code == 200
    for endpoint in (f"{run.id}/trials/{trial.id}", f"{answer.id}/reasons"):
        result = await client.get(f"{path}/{endpoint}")
        assert result.status_code == 403
        assert result.json()["error"]["details"]["required"] == "can_edit"
        assert "no-store" in result.headers["cache-control"]
    use_authz[0] = _enforce(("can_use", obj), ("can_view", obj), ("can_edit", obj))
    for endpoint, code in (
        (f"{other.id}/trials/{trial.id}", "SKILL_EVALUATION_TRIAL_NOT_FOUND"),
        (f"{run.id}/trials/{uuid4()}", "SKILL_EVALUATION_TRIAL_NOT_FOUND"),
        (f"{answer.id}/trials", "SKILL_EVALUATION_RUN_NOT_FOUND"),
        (f"{run.id}/reasons", "SKILL_EVALUATION_RUN_NOT_FOUND"),
        (f"{uuid4()}/trials/{trial.id}", "SKILL_EVALUATION_RUN_NOT_FOUND"),
    ):
        response = await client.get(f"{path}/{endpoint}")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == code
        assert PRIVATE not in response.text


async def test_feedback_uses_original_indices_on_archived_agent_run(client, db, saved):
    saved.generation_strategy = {"hidden": True}
    run = await _run(db, saved)
    path = f"{_path(saved)}/runs/{run.id}/case-feedback"
    for index in [2, 7]:
        approved = await client.put(path, json={"case_index": index, "verdict": "agree"})
        assert approved.status_code == 200, approved.text
        assert approved.json()["case_index"] == index
    for index in [0, 1, 8]:
        denied = await client.put(path, json={"case_index": index, "verdict": "agree"})
        assert denied.status_code == 422
        assert denied.json()["error"]["code"] == "SKILL_FEEDBACK_INVALID"
        assert (await client.delete(f"{path}/{index}")).status_code == 422
    assert [item["case_index"] for item in (await client.get(path)).json()] == [2, 7]
    other = await make_user(db)
    await db.commit()
    with pytest.raises(SkillFeedbackInvalid):
        await upsert_case_feedback(
            db, run=run, user_id=other.id, case_index=2, verdict="disagree", comment=None
        )
    assert (await client.delete(f"{path}/7")).status_code == 204
    assert [item["case_index"] for item in (await client.get(path)).json()] == [2]


async def test_editor_reasons_keep_case_arm_repeat_and_outlive_general_projection(
    client, db, saved, monkeypatch
):
    answer = await _run(
        db,
        saved,
        kind="answer",
        summary={"pass_rate": 0.5, "eval_feedback": [{"message": PRIVATE}]},
        case_results=[
            {
                "case_index": 7,
                "input": "derived-case-input",
                "expected": "derived-case-output",
                "with_skill": [{"reason": f"{PRIVATE}-0"}, None, {"reason": f"{PRIVATE}-2"}],
                "without_skill": [{"reason": f"{PRIVATE}-base"}],
                "grader_feedback": f"{PRIVATE}-legacy",
            },
            {"case_index": 2, "grader_feedback": f"{PRIVATE}-fallback"},
        ],
    )
    base = _path(saved)
    for path in [base.rsplit("/", 1)[0], base, f"{base}/runs"]:
        res = await client.get(path)
        assert res.status_code == 200 and PRIVATE not in res.text
    endpoint = f"{base}/runs/{answer.id}/reasons"
    reasons = await client.get(endpoint)
    assert reasons.status_code == 200, reasons.text
    assert "no-store" in reasons.headers["cache-control"]
    assert {
        (r["case_index"], r["arm"], r["repeat_index"], r["reason"]) for r in reasons.json()
    } == {
        (7, "with_skill", 0, f"{PRIVATE}-0"),
        (7, "with_skill", 2, f"{PRIVATE}-2"),
        (7, "without_skill", 0, f"{PRIVATE}-base"),
        (2, "with_skill", 0, f"{PRIVATE}-fallback"),
    }
    for age in (30, 45):
        monkeypatch.setattr(
            evaluation_trials, "utc_now_naive", lambda days=age: NOW + timedelta(days=days)
        )
        expired_reasons = await client.get(endpoint)
        assert expired_reasons.status_code == 200
        assert "no-store" in expired_reasons.headers["cache-control"]
        assert expired_reasons.json() == []
    for path in [base.rsplit("/", 1)[0], base, f"{base}/runs"]:
        expired = await client.get(path)
        assert expired.status_code == 200 and "derived-case" not in expired.text


async def test_estimates_reject_consent_fields_and_cross_kind_options(client, db, saved):
    path = f"{_path(saved)}/estimate"
    for unexpected in [
        {"command_consent": False},
        {"external_consent": False},
        {"quote_id": None},
        {"budget_usd": None},
        {"paid_consent": False},
        {"expires_at": None},
        {"case_indexes": [1]},
        {"runner_model_id": "text_fallback"},
    ]:
        response = await client.post(path, json=unexpected)
        assert response.status_code == 422, response.text
    for key in ("trigger_only", "trigger_enabled", "generate_cases"):
        response = await client.post(path, json={**AGENT, key: False})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_agent_options"
    for indexes in ([], [2, 2], [-1], [8], [0, 1, 2, 3, 4, 5], None):
        response = await client.post(path, json={**AGENT, "case_indexes": indexes})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_case_indexes"
    for overrides in [
        {"kind": "answer"},
        {"version": 1},
        {"repeats": 0},
        {"repeats": 4},
    ]:
        response = await client.post(path, json={**AGENT, **overrides})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_agent_options"
    for overrides in [
        {"case_indexes": [True]},
        {"case_indexes": ["2"]},
        {"repeats": True},
        {"runner_model_id": "unregistered"},
        {"grader_model_id": "unregistered"},
        {"baseline_comparison": "true"},
        {"runner_model_id": "https://example.org"},
    ]:
        response = await client.post(path, json={**AGENT, **overrides})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    bad = await client.post(f"{_path(saved)}/runs", json={**AGENT, "command_consent": "yes"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "VALIDATION_ERROR"
    assert bad.json()["error"]["details"][0]["loc"] == ["body", "command_consent"]
    assert await db.scalar(select(Run)) is None


def test_agent_request_defaults_and_omission_are_not_submitted_options():
    from pydantic import TypeAdapter

    from app.schemas.skill_evaluation import (
        EstimateRequest,
        RunRequest,
        SkillAgentEvaluationEstimateRequest,
        SkillAgentEvaluationRunCreateRequest,
        SkillEvaluationEstimateRequest,
    )

    estimate = TypeAdapter(EstimateRequest)
    submit = TypeAdapter(RunRequest)
    assert estimate.validate_python(None) is None and submit.validate_python(None) is None
    for body in ({}, {"version": 1}, {"kind": "answer", "version": 2}):
        legacy = estimate.validate_python(body)
        assert isinstance(legacy, SkillEvaluationEstimateRequest)
        assert legacy.kind == "answer"
        assert legacy.version == body.get("version", 1)
    agent = {"kind": "agent", "version": 2, "case_indexes": [7, 2]}
    request = estimate.validate_python(agent)
    assert isinstance(request, SkillAgentEvaluationEstimateRequest)
    assert request.case_indexes == [2, 7] and agent["case_indexes"] == [7, 2]
    assert request.repeats == 1 and request.baseline_comparison
    assert request.execution_role == request.grader_model_id == "text_primary"
    alternative = submit.validate_python({**agent, "grader_model_id": "text_fallback"})
    assert isinstance(alternative, SkillAgentEvaluationRunCreateRequest)
    assert alternative.execution_role == "text_fallback"
    assert not any(
        (alternative.command_consent, alternative.external_consent, alternative.paid_consent)
    )
    split = estimate.validate_python(
        {
            **agent,
            "case_indexes": [4, 7, 1, 0, 3],
            "repeats": 3,
            "runner_model_id": "text_fallback",
        }
    )
    assert isinstance(split, SkillAgentEvaluationEstimateRequest)
    assert split.case_indexes == [0, 1, 3, 4, 7] and split.repeats == 3
    assert split.execution_role == "text_fallback" and split.grader_model_id == "text_primary"


async def test_missing_selected_cases_and_consent_fields_never_issue_a_quote(client, saved):
    for unexpected in (
        {"paid_consent": False},
        {"external_consent": False},
        {"command_consent": False},
        {"budget_usd": "0.00"},
        {"quote_id": "quote"},
        {"expires_at": "2026-12-26T00:00:00Z"},
    ):
        invalid = await client.post(f"{_path(saved)}/estimate", json={**AGENT, **unexpected})
        assert invalid.status_code == 422
        assert invalid.json()["error"]["code"] == "VALIDATION_ERROR"
    for endpoint in ("estimate", "runs"):
        missing = await client.post(
            f"{_path(saved)}/{endpoint}", json={"version": 2, "kind": "agent"}
        )
        assert missing.status_code == 422
        assert missing.json()["error"]["code"] == "invalid_case_indexes"


async def test_agent_history_exposes_only_safe_measurements_and_codes(client, db, saved):
    run = await _run(
        db,
        saved,
        summary={
            "pass_rate": 0.5,
            "status": "insufficient",
            "reason_code": "unsafe",
            "record": {"other": PRIVATE},
        },
        benchmark={"status": "unavailable", "interval": [0.5, 1], "output": PRIVATE},
        usage={
            "measurement_state": "partial",
            "tokens_in": 7,
            "exact_cost_usd": "0.00200000",
            "slot": PRIVATE,
            "attempt_id": PRIVATE,
            "notes": PRIVATE,
        },
        case_results=[
            {
                "case_index": 2,
                "passed": True,
                "reason_code": "unapproved_reason",
                "grade": {"reason": PRIVATE},
                "files": [PRIVATE],
            }
        ],
    )
    db.add(_trial(run, reason_code="unapproved_reason"))
    await db.commit()
    for endpoint in (
        _path(saved),
        f"{_path(saved)}/runs?kind=agent",
        f"{_path(saved)}/runs/{run.id}/trials",
    ):
        response = await client.get(endpoint)
        assert response.status_code == 200
        assert PRIVATE not in response.text and "unapproved_reason" not in response.text
    agent = (await client.get(_path(saved))).json()["latest_agent_run"]
    assert agent["reason_code"] == "unsafe"
    assert agent["summary"] == {"pass_rate": 0.5, "status": "insufficient", "reason_code": "unsafe"}
    assert agent["benchmark"] == {"status": "unavailable", "interval": [0.5, 1]}
    assert agent["usage"] == {
        "measurement_state": "partial",
        "tokens_in": 7,
        "exact_cost_usd": "0.00200000",
    }
    assert agent["case_results"][0]["case_index"] == 2
    assert agent["case_results"][0]["passed"] is True


async def test_trial_listing_is_bounded_and_preserves_original_numbers(client, db, saved):
    run = await _run(db, saved, status="running")
    db.add_all(
        _trial(run, case_index=index, repeat_index=repeat, arm=arm)
        for index in (0, 1, 2, 4, 7)
        for repeat in range(3)
        for arm in ("with_skill", "without_skill")
    )
    db.add(_trial(run, case_index=3, created_at=NOW))
    await db.commit()
    summary = await client.get(f"{_path(saved)}/runs/{run.id}/trials")
    assert summary.status_code == 200
    assert len(summary.json()) == 30
    assert {row["case_index"] for row in summary.json()} == {0, 1, 2, 4, 7}


@pytest.mark.parametrize(
    ("status", "ended"), [("queued", 0), ("running", 2), ("completed", 4), ("cancelled", 1)]
)
async def test_agent_progress_does_not_invent_unstarted_trials(client, db, saved, status, ended):
    before = (await client.get(_path(saved))).json()
    assert before["latest_run"] is None and before["latest_agent_run"] is None
    run = await _run(db, saved, status=status)
    pairs = [(n, arm) for n in (2, 7) for arm in ("with_skill", "without_skill")]
    for n, arm in pairs[:ended]:
        db.add(_trial(run, case_index=n, arm=arm))
    await db.commit()
    result = (await client.get(_path(saved))).json()["latest_agent_run"]
    assert result["status"] == status
    assert result["completed_trials"] == ended and result["max_trials"] == 4
    assert result["unmeasured_trials"] == 0


async def test_manual_case_create_and_edit_normalize_before_storage(client, saved):
    from tests.skill_intake.test_case_normalization import CASES, assert_case_roundtrip

    root = _path(saved).rsplit("/", 1)[0]
    body = {"name": "보존할 사례", "evals": CASES}
    created = await client.post(root, json=body)
    assert created.status_code == 201, created.text
    assert_case_roundtrip(created.json()["evals"])
    original = created.json()["id"]
    headers = {"If-Match": f'"{original}"'}
    invalid = {"name": "잘못된 사례", "evals": [{"input": "다른 내용", "question": "원문"}]}
    for rejected in (
        await client.post(root, json=invalid),
        await client.put(f"{root}/{original}", headers=headers, json=invalid),
    ):
        assert rejected.status_code == 422 and rejected.json()["error"]["code"] == "invalid_cases"
    edited = await client.put(
        f"{root}/{original}", headers=headers, json={**body, "name": "새 이름"}
    )
    assert edited.status_code == 201, edited.text
    assert_case_roundtrip(edited.json()["evals"])
    for identifier in (original, edited.json()["id"]):
        fetched = await client.get(f"{root}/{identifier}")
        assert_case_roundtrip(fetched.json()["evals"])


async def test_version_links_do_not_publish_unrelated_cases(client, db, saved):
    endpoint = _path(saved)
    for version in (str(saved.id), f'"{uuid4()}"'):
        stale = await client.delete(endpoint, headers={"If-Match": version})
        assert stale.status_code == 412 and stale.json()["error"]["details"]["latest"] == str(
            saved.id
        )
    other = await make_user(db)
    other_cases = EvaluationSet(
        user_id=other.id,
        skill_id=saved.skill_id,
        name="보이지 않는 세트",
        evals=[{"input": "다른 사례"}],
        generation_strategy={"previous": str(saved.id)},
    )
    db.add(other_cases)
    await db.flush()
    saved.generation_strategy = {"hidden": True, "successor": str(other_cases.id)}
    await db.commit()
    hidden = await client.get(endpoint)
    assert hidden.json()["latest_visible_id"] is None
    assert str(other_cases.id) not in hidden.text
    missing = await client.get(endpoint.replace(str(saved.id), str(other_cases.id)))
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "SKILL_EVALUATION_SET_NOT_FOUND"
    conflict = await client.delete(endpoint, headers={"If-Match": f'"{saved.id}"'})
    assert conflict.status_code == 412 and conflict.json()["error"]["details"] == {"latest": None}


async def test_agent_scope_includes_tenant_org_and_user_when_rls_is_disabled(db, saved):
    from dataclasses import replace

    from app.exceptions import AppError
    from app.models.skill import Skill
    from app.services import skill_evaluation_service as service
    from app.services import skill_evaluation_views as views

    skill = await db.get(Skill, saved.skill_id)
    assert skill is not None
    parent = {"user_id": TEST_USER_ID, "skill": skill, "evaluation_set": saved}
    agent = await _run(db, saved)
    trial = _trial(agent)
    db.add(trial)
    await db.commit()
    owner = unit_context(TEST_USER_ID)
    for field in ("user_id", "tenant_id", "org_id"):
        foreign = replace(owner, **{field: uuid4()})
        assert await service.get_run(db, **parent, run_id=agent.id, context=foreign) is None
        assert await service.list_runs(db, **parent, kind="agent", context=foreign) == []
        assert await views.trial_summaries(db, foreign, agent) == []
        with pytest.raises(AppError) as missing:
            await views.trial_detail(db, foreign, agent, trial.id)
        assert missing.value.code == "SKILL_EVALUATION_TRIAL_NOT_FOUND"
    assert await service.list_runs(db, **parent, kind="agent") == []
    assert await service.get_run(db, **parent, run_id=agent.id) is None


async def test_answer_readmission_and_cancel_do_not_expose_reasons(
    client, db, tmp_path, monkeypatch
):
    from uuid import UUID

    from tests.skill_intake.test_answer_compatibility import prepare

    _, path, consent = await prepare(client, db, tmp_path, monkeypatch)
    cases = await db.get_one(EvaluationSet, UUID(path.split("/")[-2]))
    agent = await _run(
        db, cases, run_config={"v": 2, "quote": {"kind": "agent", "quote_id": consent["quote_id"]}}
    )
    accepted = await client.post(path, json=consent)
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["kind"] == "answer" and accepted.json()["id"] != str(agent.id)
    answer = await db.get_one(Run, UUID(accepted.json()["id"]))
    answer.case_results = [{"case_index": 0, "with_skill": [{"goal_met": 1, "reason": PRIVATE}]}]
    await db.commit()
    again = await client.post(path, json=consent)
    assert again.status_code == 201 and again.json()["id"] == str(answer.id)
    assert PRIVATE not in again.text
    assert again.json()["case_results"][0]["with_skill"] == [{"goal_met": 1}]
    cancelled = await client.post(f"{path}/{answer.id}/cancel", json={"reason": "user"})
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled" and PRIVATE not in cancelled.text


async def test_legacy_answer_reasons_keep_original_retention_and_mask_sensitive_text(
    db, saved, client, monkeypatch
):
    legacy = await _run(
        db,
        saved,
        kind="answer",
        run_config=None,
        grader_prompt_version="1",
        case_results=[{"grader_feedback": "검토 의견 Bearer hidden"}],
    )
    monkeypatch.setattr(evaluation_trials, "utc_now_naive", lambda: NOW + timedelta(days=90))
    detail = await client.get(f"{_path(saved)}/runs/{legacy.id}/reasons")
    assert detail.status_code == 200 and "hidden" not in detail.text
    assert detail.json()[0]["reason"].startswith("검토 의견")
    assert detail.json()[0]["case_index"] == 0


@pytest.mark.parametrize(
    "code",
    [
        "quote_expired",
        "budget_exceeded",
        "denied",
        "approval_required",
        "unknown_price",
        "unknown_limit",
    ],
)
async def test_agent_limit_and_consent_codes_outlive_details(client, db, saved, code):
    from app.skills.intake.maintenance import erase_run_payload

    run = await _run(
        db,
        saved,
        status="failed",
        summary={"status": "failed", "reason_code": code, "details": PRIVATE},
        usage={"measurement_state": "not_called", "model_calls": 0},
    )
    trial = _trial(run, status="unmeasured", reason_code=code, passed=None)
    db.add(trial)
    await db.commit()
    runs = f"{_path(saved)}/runs"
    trials = f"{runs}/{run.id}/trials"
    for archive in (False, True):
        if archive:
            await erase_run_payload(db, unit_context(TEST_USER_ID), run)
            await db.commit()
        [history] = (await client.get(f"{runs}?kind=agent")).json()
        latest = (await client.get(_path(saved))).json()["latest_agent_run"]
        assert history == latest
        assert PRIVATE not in str(history)
        assert history["reason_code"] == code
        assert history["summary"] == {"status": "failed", "reason_code": code}
        assert history["usage"] == {"measurement_state": "not_called", "model_calls": 0}
        [summary] = (await client.get(trials)).json()
        detail = (await client.get(f"{trials}/{trial.id}")).json()
        assert summary["reason_code"] == detail["reason_code"] == code
        if archive:
            assert detail["record_status"] == "expired"
            assert PRIVATE not in str(detail)


def test_agent_quote_exposes_matching_slot_identity_and_cannot_fall_back_to_answer():
    from pydantic import TypeAdapter, ValidationError

    from app.schemas.skill_evaluation import EstimateResponse, SkillAgentEvaluationRunEstimate

    adapter = TypeAdapter(EstimateResponse)
    identity = {"provider": "fixture", "model_name": "runner"}
    internal = {**identity, "base_url": PRIVATE, "credential_id": PRIVATE}
    quote = {
        "kind": "agent",
        "quote_id": "fixture",
        "revision_id": "revision",
        "expires_at": "2026-12-26T10:15:00Z",
        "rate_version": "rate",
        "case_count": 2,
        "case_indexes": [2, 7],
        "max_trials": 4,
        "max_model_calls": 40,
        "maximum_usd": "0.42000000",
        "provider": "fixture",
        "runner_model": "runner",
        "model_call_count": 40,
        "estimated_seconds": 60,
        "timeout_seconds": 3600,
        "estimated_cost_usd": 0.42,
        "uses_baseline_comparison": True,
        "trial_timeout_seconds": 600,
        "call_timeout_seconds": 60,
        "slot_models": {"agent": internal},
    }
    model = adapter.validate_python(quote)
    assert isinstance(model, SkillAgentEvaluationRunEstimate)
    assert model.model_dump()["slot_models"] == {"agent": identity}
    assert PRIVATE not in model.model_dump_json()
    grade = {"provider": "second", "model_name": "grader"}
    split = adapter.validate_python({**quote, "slot_models": {"agent": internal, "grade": grade}})
    assert isinstance(split, SkillAgentEvaluationRunEstimate)
    assert split.model_dump()["slot_models"] == {"agent": identity, "grade": grade}
    for changed in (
        {"slot_models": None},
        {"slot_models": {"grade": grade}},
        {"provider": "second"},
        {"runner_model": "grader"},
        {"maximum_usd": "0.42"},
    ):
        with pytest.raises(ValidationError):
            adapter.validate_python({**quote, **changed})


async def test_private_evaluation_routes_recheck_each_parent_without_rls(
    client, db, saved, test_app, monkeypatch
):
    from tests.skill_intake.evaluation_scope import assert_foreign_actors_cannot_access_evaluation

    run = await _run(db, saved)
    trial = _trial(run)
    db.add(trial)
    await db.commit()
    path = _path(saved)
    await assert_foreign_actors_cannot_access_evaluation(
        client, test_app, monkeypatch, path=path, current=path, run_id=run.id, trial_id=trial.id
    )
    assert (await client.get(path)).json()["id"] == str(saved.id)
    assert (await client.get(f"{path}/runs/{run.id}/trials/{trial.id}")).status_code == 200


@pytest.mark.parametrize("path", [None, "legacy"])
async def test_finished_runs_of_the_closed_send_path_stay_readable(client, db, saved, path):
    def config(kind):
        quote = {"kind": kind, "options": OPTIONS, "max_trials": 4}
        return {"v": 2, "quote": quote if path is None else {**quote, "send_path": path}}

    answer = await _run(
        db,
        saved,
        kind="answer",
        run_config=config("answer"),
        case_results=[{"grader_feedback": PRIVATE}],
    )
    agent = await _run(db, saved, run_config=config("agent"))
    trial = _trial(agent)
    db.add(trial)
    await db.commit()
    root = _path(saved)
    latest = (await client.get(root)).json()
    for run, name in ((answer, "latest_run"), (agent, "latest_agent_run")):
        [shown] = (await client.get(f"{root}/runs?kind={run.kind}")).json()
        assert shown == latest[name]
        assert (shown["id"], shown["status"]) == (str(run.id), "completed")
        assert shown["summary"] == run.summary
    reasons = await client.get(f"{root}/runs/{answer.id}/reasons")
    assert reasons.status_code == 200 and reasons.json()[0]["reason"] == PRIVATE
    record = await client.get(f"{root}/runs/{agent.id}/trials/{trial.id}")
    assert record.status_code == 200 and record.json()["grade"]["reason"] == PRIVATE


@pytest.mark.parametrize("prompt", ["1", "independent-3", "independent-4", "independent-5"])
async def test_only_v2_answers_have_a_reason_deadline(
    client, db, saved, prompt, monkeypatch, use_authz
):
    obj = f"skill:{saved.skill_id}"
    use_authz.append(_enforce(("can_use", obj), ("can_view", obj), ("can_edit", obj)))
    legacy = prompt == "1"
    answer = await _run(
        db,
        saved,
        kind="answer",
        status="running",
        eval_schema_version=1 if legacy else 2,
        grader_prompt_version=prompt,
        run_config=None if legacy else {"v": 2, "quote": {"prompt": prompt}},
    )
    path = _path(saved)
    runs = f"{path}/runs"
    assert (await client.get(runs)).json()[0]["reasons_expire_at"] is None
    answer.status = "completed"
    answer.completed_at = NOW
    answer.case_results = [{"grader_feedback": PRIVATE}]
    await db.commit()
    expected = None if legacy else "2027-01-25T08:00:00Z"
    for item in (
        (await client.get(runs)).json()[0],
        (await client.get(path)).json()["latest_run"],
        (await client.get(path.rsplit("/", 1)[0])).json()[0]["latest_run"],
    ):
        assert item["reasons_expire_at"] == expected
        assert "run_config" not in item and PRIVATE not in str(item)
    reasons = f"{runs}/{answer.id}/reasons"
    boundary = NOW + timedelta(days=30)
    monkeypatch.setattr(
        evaluation_trials, "utc_now_naive", lambda: boundary - timedelta(microseconds=1)
    )
    assert (await client.get(reasons)).json()[0]["reason"] == PRIVATE
    use_authz[0] = _enforce(("can_use", obj), ("can_view", obj))
    revoked = await client.get(reasons)
    assert revoked.status_code == 403 and PRIVATE not in revoked.text
    assert "no-store" in revoked.headers["cache-control"]
    use_authz[0] = _enforce(("can_use", obj), ("can_view", obj), ("can_edit", obj))
    for age in (30, 90):
        monkeypatch.setattr(
            evaluation_trials, "utc_now_naive", lambda days=age: NOW + timedelta(days=days)
        )
        detail = await client.get(reasons)
        assert detail.status_code == 200 and "no-store" in detail.headers["cache-control"]
        assert (PRIVATE in detail.text) is legacy
        assert (await client.get(runs)).json()[0]["reasons_expire_at"] == expected
