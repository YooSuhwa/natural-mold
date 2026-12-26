from copy import deepcopy
from uuid import UUID

import pytest
from sqlalchemy import select

from app.models.organization import Tenant
from app.models.skill_evaluation import SkillEvaluationRun, SkillEvaluationSet
from app.skills.intake import evaluation, paid
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.skill_intake.test_agent_evaluation_api import _path, _run
from tests.skill_intake.test_answer_compatibility import OLD, prepare, submit
from tests.skill_intake.test_case_normalization import (
    CASES,
    assert_case_roundtrip,
    prepare_case_set,
)
from tests.test_skill_evaluation_set_preparation import _package_skill


@pytest.mark.parametrize("source", ["builder", "embedded", "generated", "manual"])
async def test_saved_inputs_survive_api_revision_without_reassigning_feedback(
    client, db, tmp_path, source
):
    if source == "manual":
        skill = await _package_skill(db, tmp_path, eval_payload=None)
        await db.commit()
        created = await client.post(
            f"/api/skills/{skill.id}/evaluations",
            json={"name": "직접 만든 평가", "evals": CASES},
        )
        assert created.status_code == 201, created.text
        saved = await db.get_one(SkillEvaluationSet, UUID(created.json()["id"]))
    else:
        saved = await prepare_case_set(db, tmp_path, source)
    run = await _run(
        db,
        saved,
        run_config={
            "v": 2,
            "quote": {"kind": "agent", "options": {"case_indexes": [2]}, "max_trials": 1},
        },
        case_results=[{"case_index": 2, "passed": True}],
    )
    original = _path(saved)
    feedback = f"{original}/runs/{run.id}/case-feedback"
    opinion = {"case_index": 2, "verdict": "agree", "comment": "원본의 세 번째 사례"}
    assert (await client.put(feedback, json=opinion)).status_code == 200
    initial = await client.get(original)
    assert initial.status_code == 200, initial.text
    cases = initial.json()["evals"]
    assert_case_roundtrip(cases)
    revised = await client.put(
        original,
        headers={"If-Match": f'"{saved.id}"'},
        json={"name": "수정한 평가", "evals": cases},
    )
    assert revised.status_code == 201, revised.text
    successor = revised.json()["id"]
    assert successor != str(saved.id)
    latest = original.replace(str(saved.id), successor)
    refreshed = (await client.get(latest)).json()
    assert refreshed["latest_agent_run"] is None
    assert refreshed["latest_visible_id"] == successor
    assert_case_roundtrip(refreshed["evals"])
    assert evaluation.same_json(refreshed["evals"], cases)
    archived = (await client.get(original)).json()
    assert evaluation.same_json(archived["evals"], cases)
    assert archived["latest_visible_id"] == successor
    assert archived["latest_agent_run"]["case_indexes"] == [2]
    assert archived["latest_agent_run"]["case_results"] == [{"case_index": 2, "passed": True}]
    [comment] = (await client.get(feedback)).json()
    assert {key: comment[key] for key in opinion} == opinion
    moved = await client.get(f"{latest}/runs/{run.id}/case-feedback")
    assert (
        moved.status_code == 404
        and moved.json()["error"]["code"] == "SKILL_EVALUATION_RUN_NOT_FOUND"
    )


@pytest.mark.parametrize("version", OLD)
async def test_accepted_legacy_answer_only_replays_identical_consent(
    client, db, tmp_path, monkeypatch, version
):
    with monkeypatch.context() as legacy:
        legacy.setattr(paid, "PROMPT", version)
        _, path, consent = await prepare(client, db, tmp_path, monkeypatch)
    first = await client.post(path, json=consent)
    assert first.status_code == 409 and first.json()["error"]["code"] == "quote_changed"
    assert await db.scalar(select(SkillEvaluationRun)) is None
    with monkeypatch.context() as legacy:
        legacy.setattr(paid, "PROMPT", version)
        accepted = await submit(client, db, path, consent)
    assert accepted.run_config and accepted.run_config["quote"]["prompt"] == version
    assert paid.PROMPT == "independent-5"
    snapshot = deepcopy(accepted.run_config)
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    for revision, enabled in enumerate((False, True, False), start=1):
        tenant.settings = {
            **(tenant.settings or {}),
            "skill_agent_evaluation": {"enabled": enabled, "revision": revision},
        }
        await db.commit()
        replay = await client.post(path, json=consent)
        assert replay.status_code == 201, replay.text
        assert replay.json()["id"] == str(accepted.id) and replay.json()["kind"] == "answer"
        await db.refresh(accepted)
        assert evaluation.same_json(accepted.run_config, snapshot)
    for changed in (
        {"repeats": 2},
        {"baseline_comparison": False},
        {"trigger_enabled": False},
        {"paid_consent": False},
        {"external_consent": False},
        {"budget_usd": "0.00000001"},
    ):
        rejected = await client.post(path, json={**consent, **changed})
        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["error"]["code"] in ("quote_changed", "consent_required")
    stored = (await db.scalars(select(SkillEvaluationRun))).one()
    assert stored.id == accepted.id
    assert evaluation.same_json(stored.run_config, snapshot)
    assert isinstance(snapshot["quote"], dict)
    for changed in (
        {"paid_consent": False},
        {"external_consent": False},
        {"budget": "0.00000001"},
        {"quote": {**snapshot["quote"], "cost": "0.00000001"}},
    ):
        accepted.run_config = {**snapshot, **changed}
        await db.commit()
        rejected = await client.post(path, json=consent)
        assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "quote_changed"
        assert (await db.scalars(select(SkillEvaluationRun))).one().id == accepted.id


async def test_answer_reason_details_match_each_saved_grading_decision(
    client, db, tmp_path, monkeypatch
):
    from tests.skill_intake.test_answer_compatibility import run_masked_reasons

    path, completed = await run_masked_reasons(client, db, tmp_path, monkeypatch)
    run_id = completed.id
    await db.commit()
    saved = await db.scalar(
        select(SkillEvaluationRun.case_results).where(SkillEvaluationRun.id == run_id)
    )
    reasons = await client.get(f"{path}/{run_id}/reasons")
    assert reasons.status_code == 200, reasons.text
    assert "no-store" in reasons.headers["cache-control"]
    assert saved
    case = saved[0]
    assert isinstance(case, dict)
    expected = []
    for arm in ("with_skill", "without_skill"):
        grades = case[arm]
        assert isinstance(grades, list) and len(grades) == 3
        for index, grade in enumerate(grades):
            assert isinstance(grade, dict) and isinstance(grade["reason"], str)
            expected.append((0, index, arm, grade["reason"]))
    actual = [
        (row["case_index"], row["repeat_index"], row["arm"], row["reason"])
        for row in reasons.json()
    ]
    assert actual == expected
    for endpoint in [path, path.removesuffix("/runs")]:
        public = await client.get(endpoint)
        assert public.status_code == 200 and '"reason":' not in public.text
        assert "grader_feedback" not in public.text


async def test_expiry_preserves_user_cases_feedback_audit_and_charges(
    client, db, tmp_path, monkeypatch
):
    from datetime import timedelta

    from app.models.audit_event import AuditEvent
    from app.models.execution_contract import ChargeLink
    from app.skills.intake.maintenance import expire_evaluation_payloads
    from tests.skill_intake.test_answer_compatibility import run_masked_reasons

    runs, completed = await run_masked_reasons(client, db, tmp_path, monkeypatch)
    run_id = completed.id
    await db.commit()
    finished = await db.scalar(
        select(SkillEvaluationRun.completed_at).where(SkillEvaluationRun.id == run_id)
    )
    assert finished is not None
    feedback = f"{runs}/{run_id}/case-feedback"
    body = {"case_index": 0, "verdict": "agree", "comment": "보존해야 하는 의견"}
    assert (await client.put(feedback, json=body)).status_code == 200
    reasons = f"{runs}/{run_id}/reasons"
    assert len((await client.get(reasons)).json()) == 6

    async def snapshot():
        saved = (await client.get(runs.removesuffix("/runs"))).json()
        [history] = (await client.get(runs)).json()
        [comment] = (await client.get(feedback)).json()
        charges = (
            await db.execute(
                select(
                    ChargeLink.charge_id,
                    ChargeLink.attempt_id,
                    ChargeLink.event_id,
                    ChargeLink.amount,
                    ChargeLink.state,
                    ChargeLink.evidence_ref,
                ).order_by(ChargeLink.charge_id)
            )
        ).all()
        audits = (
            await db.execute(
                select(
                    AuditEvent.id,
                    AuditEvent.action,
                    AuditEvent.target_id,
                    AuditEvent.event_metadata,
                )
                .where(AuditEvent.target_id == str(run_id))
                .order_by(AuditEvent.id)
            )
        ).all()
        assert charges and audits
        assert all(comment[key] == value for key, value in body.items())
        assert saved["latest_run"] == history
        return (
            saved["id"],
            saved["evals"],
            history["summary"]["pass_rate"],
            history["summary"]["average_duration_ms"],
            history["benchmark"]["with_average_tokens"],
            {
                key: history["usage"][key]
                for key in ("model_calls", "tokens_in", "tokens_out", "exact_cost_usd")
            },
            comment,
            charges,
            audits,
        )

    before = await snapshot()
    for age in (30, 45):
        await expire_evaluation_payloads(db, finished + timedelta(days=age))
        await db.commit()
        assert await snapshot() == before
        assert (await client.get(reasons)).json() == []
        config = await db.scalar(
            select(SkillEvaluationRun.run_config).where(SkillEvaluationRun.id == run_id)
        )
        assert config and config["payload_expired"] is True
