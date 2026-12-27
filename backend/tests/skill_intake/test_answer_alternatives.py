import json

import pytest

from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.skills.intake import evaluation, paid
from tests.skill_intake.test_answer_compatibility import SCORE, reply, submit, use_provider
from tests.skill_intake.test_evaluation import _install_for_evaluation
from tests.skill_intake.test_workflow import ROOT, TEXT, run_job


def test_alternative_limit_excludes_the_target():
    names = [f"notes-{i}" for i in range(9)]
    case = {"input": "작업", "expected_skill": "memo", "acceptable_alternates": ["memo", *names]}
    rows = evaluation.normalize_cases([case], slug="memo")
    assert paid.alternatives(rows, "memo") == set(names)
    case["acceptable_alternates"] = [*names, "one-more"]
    with pytest.raises(ValueError, match="invalid_acceptable_skills"):
        evaluation.normalize_cases([case], slug="memo")


async def test_allowed_alternative_is_scored_only_during_selection(
    client, db, tmp_path, monkeypatch
):
    skill = await _install_for_evaluation(db, client, tmp_path, monkeypatch)
    await db.commit()
    headers = {"Idempotency-Key": "alternate"}
    other = {key: value.replace("memo", "minutes") for key, value in TEXT.items()}
    started = await client.post(ROOT + "/text", headers=headers, json=other)
    assert started.status_code == 202, started.text
    path = ROOT + "/" + started.json()["id"]
    await run_job()
    view = (await client.get(path)).json()
    proof = {key: view[key] for key in ("report_digest", "decision_digest")}
    committed = await client.post(path + "/commit", headers=headers, json=proof)
    assert committed.status_code == 201, committed.text

    path = f"/api/skills/{skill.id}/evaluations"
    rows = evaluation.normalize_cases(
        [
            {
                "prompt": "담당자 정리",
                "expected_output": "표",
                "acceptable_alternates": ["minutes"],
                "expected_skill": skill.slug,
            }
        ],
        slug=skill.slug,
    )
    saved = await client.post(path, json={"name": "선택", "evals": rows})
    assert saved.status_code == 201, saved.text
    path += "/" + saved.json()["id"]
    worker = SkillEvaluationWorker()
    monkeypatch.setattr("app.routers.skill_evaluations.skill_evaluation_worker", worker)
    options = {"version": 2, "trigger_enabled": True, "baseline_comparison": False}
    estimate = await client.post(path + "/estimate", json=options)
    assert estimate.status_code == 200, estimate.text
    quote = estimate.json()
    run = await submit(
        client,
        db,
        path + "/runs",
        {
            **options,
            "quote_id": quote["quote_id"],
            "budget_usd": quote["maximum_usd"],
            "expires_at": quote["expires_at"],
            "paid_consent": True,
            "external_consent": True,
        },
    )

    def answer(system, body):
        if system.startswith("Return only"):
            assert set(body["allowed_slugs"]) == {"memo", "minutes"}
            return reply('"minutes"')
        assert "minutes" not in json.dumps(body)
        if system.startswith("Answer"):
            assert set(body) == {"task", "instructions", "files"}
            assert "memo" in body["instructions"]
            return reply("목록")
        assert body == {"task": "담당자 정리", "expected": "표", "answer": "목록"}
        return reply(json.dumps({**SCORE, "goal_met": 0}))

    use_provider(monkeypatch, answer)
    done = await worker.run_once(db, run.id)
    assert done and done.status == "completed" and done.case_results
    row = done.case_results[0]
    assert isinstance(row, dict)
    assert row["selection_rate"] == 1 and row["target_recall"] == 0
    assert row["pass_rate"] == 0
