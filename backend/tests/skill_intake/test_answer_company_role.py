import json

import pytest
from sqlalchemy import select

from app.models.execution_contract import Attempt, ChargeLink
from app.models.skill_evaluation import SkillEvaluationRun
from app.models.system_llm_setting import SystemLlmSetting
from app.skills.intake import paid
from tests.authz.e07_support import set_limit
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.skill_intake.test_answer_compatibility import (
    SCORE,
    prepare,
    reply,
    submit,
    use_provider,
)


async def partial_override(db, missing):
    platform = await db.scalar(
        select(SystemLlmSetting).filter_by(tenant_id=None, role="text_primary")
    )
    assert platform and platform.credential_id and platform.model_name
    company = SystemLlmSetting(
        tenant_id=TEST_TENANT_ID,
        role=platform.role,
        credential_id=None if missing == "credential" else platform.credential_id,
        model_name=None if missing == "model" else platform.model_name,
    )
    db.add(company)
    await db.commit()
    return company


@pytest.mark.parametrize("missing", ["credential", "model"])
async def test_answer_cannot_estimate_or_accept_a_quote_using_partial_company_role(
    client, db, tmp_path, monkeypatch, missing
):
    _, path, consent = await prepare(client, db, tmp_path, monkeypatch)
    estimate = path.removesuffix("/runs") + "/estimate"
    options = {
        key: consent[key]
        for key in ("version", "repeats", "trigger_enabled", "baseline_comparison")
    }
    await set_limit(db, allow_system_models=True)
    company = await partial_override(db, missing)
    quote = await client.post(estimate, json=options)
    assert quote.status_code == 409, quote.text
    assert (await client.post(path, json=consent)).status_code == 409
    assert await db.scalar(select(SkillEvaluationRun)) is None
    assert await db.scalar(select(Attempt)) is None

    company.credential_id = None
    company.model_name = None
    await db.commit()
    assert (await client.post(estimate, json=options)).status_code == 200
    fallback = await client.post(estimate, json={**options, "grader_model_id": "text_fallback"})
    assert fallback.status_code == 409
    await set_limit(db, allow_system_models=False)
    assert (await client.post(estimate, json=options)).status_code == 409


@pytest.mark.parametrize("missing", ["credential", "model"])
@pytest.mark.parametrize("phase", ["queued", "resolving"])
async def test_answer_does_not_bill_platform_if_company_role_became_incomplete_after_consent(
    client, db, tmp_path, monkeypatch, missing, phase
):
    worker, path, consent = await prepare(
        client, db, tmp_path, monkeypatch, cases=[{"input": "가", "expected": "답"}], compare=False
    )
    await set_limit(db, allow_system_models=True)
    run = await submit(client, db, path, consent)
    if phase == "queued":
        await partial_override(db, missing)
    sent = []

    def answer(system, body):
        sent.append(system)
        return reply(
            "답" if system.startswith("Answer") else json.dumps(SCORE), finish_reason="stop"
        )

    use_provider(monkeypatch, answer)
    if phase == "resolving":
        provider = paid.provider

        async def change_during_resolution(db, plan):
            model = await provider(db, plan)
            await partial_override(db, missing)
            return model

        monkeypatch.setattr(paid, "provider", change_during_resolution)
    failed = await worker.run_once(db, run.id)
    assert sent == []
    assert await db.scalar(select(Attempt)) is None
    assert await db.scalar(select(ChargeLink)) is None
    assert failed and failed.status == "failed"
