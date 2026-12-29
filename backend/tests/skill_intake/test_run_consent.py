from __future__ import annotations

from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.execution_contract import Attempt, ChargeLink, Reservation
from app.models.skill_evaluation import SkillEvaluationRun
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.skills.intake import paid_transport
from tests.skill_intake.test_evaluation import _install_for_evaluation


@pytest.fixture
async def quoted_run(client, db, tmp_path, monkeypatch):
    skill = await _install_for_evaluation(db, client, tmp_path, monkeypatch)
    await db.commit()
    path = f"/api/skills/{skill.id}/evaluations"
    cases = [{"input": "회의록 요약", "expected": "다음 일정"}]
    created = await client.post(path, json={"name": "회의록", "evals": cases})
    assert created.status_code == 201, created.text
    path += "/" + created.json()["id"]
    options = {"version": 2, "trigger_enabled": False, "baseline_comparison": False}
    estimate = await client.post(path + "/estimate", json=options)
    assert estimate.status_code == 200, estimate.text
    quote = estimate.json()
    request = {
        **options,
        "quote_id": quote["quote_id"],
        "expires_at": quote["expires_at"],
        "budget_usd": quote["maximum_usd"],
        "paid_consent": True,
        "external_consent": True,
    }

    async def unexpected(*args):
        pytest.fail("Both consents are required before opening a model connection")

    monkeypatch.setattr(paid_transport, "resolve_answer_key", unexpected)
    worker = SkillEvaluationWorker()
    monkeypatch.setattr("app.routers.skill_evaluations.skill_evaluation_worker", worker)
    return path + "/runs", request, worker


async def _no_spending(db: AsyncSession) -> None:
    assert await db.scalar(select(Reservation)) is None
    assert await db.scalar(select(Attempt)) is None
    assert await db.scalar(select(ChargeLink)) is None


@pytest.mark.parametrize("field", ["paid_consent", "external_consent"])
async def test_declining_either_consent_keeps_the_quote_usable(client, db, quoted_run, field):
    path, request, _ = quoted_run
    refused = await client.post(path, json={**request, field: False})
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "consent_required"
    assert await db.scalar(select(SkillEvaluationRun)) is None
    await _no_spending(db)

    accepted = await client.post(path, json=request)
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["status"] == "queued"


@pytest.mark.parametrize("field", ["paid_consent", "external_consent"])
async def test_saved_run_missing_a_consent_stops_before_reserving_money(
    client, db, quoted_run, field
):
    path, request, worker = quoted_run
    accepted = await client.post(path, json=request)
    assert accepted.status_code == 201, accepted.text
    run_id = UUID(accepted.json()["id"])
    run = await db.get_one(SkillEvaluationRun, run_id)
    assert run.run_config and run.run_config[field] is True
    run.run_config = {key: value for key, value in run.run_config.items() if key != field}
    await db.commit()

    await worker.run_once(db, run_id)
    await db.commit()

    history = await client.get(path)
    assert history.status_code == 200
    saved = next(item for item in history.json() if item["id"] == str(run_id))
    assert saved["status"] == "failed"
    assert saved["error_message"] == "evaluation_interrupted"
    await _no_spending(db)
