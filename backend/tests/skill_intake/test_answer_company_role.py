import json

import pytest
from sqlalchemy import select

from app.authz.company_catalog import CREDENTIAL_ORGS_KEY, MODEL_ORGS_KEY, with_designation
from app.models.credential import Credential
from app.models.execution_contract import Attempt, ChargeLink
from app.models.model import Model
from app.models.organization import Organization, Tenant
from app.models.skill_evaluation import SkillEvaluationRun
from app.models.system_llm_setting import SystemLlmSetting
from app.skills.intake import paid_transport
from tests.authz.e07_support import credential, set_limit
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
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
        resolve = paid_transport.resolve_answer_key

        async def change_during_resolution(*args):
            key = await resolve(*args)
            await partial_override(db, missing)
            return key

        monkeypatch.setattr(paid_transport, "resolve_answer_key", change_during_resolution)
    failed = await worker.run_once(db, run.id)
    assert sent == []
    assert await db.scalar(select(Attempt)) is None
    assert await db.scalar(select(ChargeLink)) is None
    assert failed and failed.status == "failed"


@pytest.mark.parametrize("block", ["hidden", "company", "org", "designation", "host"])
async def test_answer_rechecks_model_access_for_estimate_and_consent(
    client, db, tmp_path, monkeypatch, block
):
    _, path, consent = await prepare(client, db, tmp_path, monkeypatch)
    model = await db.scalar(select(Model).filter_by(model_name="local-fixture"))
    assert model
    if block == "hidden":
        model.is_visible = False
    elif block == "host":
        setting = await db.scalar(select(SystemLlmSetting).filter_by(role="text_primary"))
        key = await db.get_one(Credential, setting.credential_id)
        key.allowed_hosts = ["another.invalid"]
    elif block == "designation":
        tenant = await db.get_one(Tenant, TEST_TENANT_ID)
        tenant.settings = with_designation(tenant.settings, MODEL_ORGS_KEY, model.id, [])
    else:
        owner = (
            await db.get_one(Tenant, TEST_TENANT_ID)
            if block == "company"
            else await db.get_one(Organization, TEST_ORG_ID)
        )
        deny = {"items": [{"id": str(model.id), "type": "model", "enabled": False}]}
        owner.settings = {**(owner.settings or {}), "catalog_policy": deny}
    await db.commit()

    quote = await client.post(path.removesuffix("/runs") + "/estimate", json={"version": 2})
    refused = await client.post(path, json=consent)
    assert quote.status_code == refused.status_code == 409
    assert quote.json()["error"]["code"] == refused.json()["error"]["code"] == "pricing_unavailable"
    assert await db.scalar(select(SkillEvaluationRun)) is None
    assert await db.scalar(select(Attempt)) is None


@pytest.mark.parametrize("phase", ["queued", "resolving"])
async def test_answer_rechecks_company_key_access_after_consent(
    client, db, tmp_path, monkeypatch, phase
):
    worker, path, consent = await prepare(
        client, db, tmp_path, monkeypatch, cases=[{"input": "질문"}], compare=False
    )
    await set_limit(db, allow_system_models=False)
    key = await credential(db, tenant_id=TEST_TENANT_ID, key="synthetic-company")
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = with_designation(tenant.settings, CREDENTIAL_ORGS_KEY, key.id, [TEST_ORG_ID])
    db.add(
        SystemLlmSetting(
            role="text_primary",
            model_name="local-fixture",
            tenant_id=tenant.id,
            credential_id=key.id,
        )
    )
    await db.commit()
    estimate = path.removesuffix("/runs") + "/estimate"
    options = {
        field: consent[field]
        for field in ("version", "repeats", "trigger_enabled", "baseline_comparison")
    }
    response = await client.post(estimate, json=options)
    assert response.status_code == 200, response.text
    quote = response.json()
    assert quote["maximum_usd"] == consent["budget_usd"]
    consent.update(quote_id=quote["quote_id"], expires_at=quote["expires_at"])
    run = await submit(client, db, path, consent)

    async def revoke():
        tenant.settings = with_designation(tenant.settings, CREDENTIAL_ORGS_KEY, key.id, [])
        await db.commit()

    use_provider(monkeypatch, lambda *_: pytest.fail("조직 권한을 잃은 회사 키로 전송했습니다."))
    if phase == "queued":
        await revoke()
        assert (await client.post(path, json=consent)).status_code == 409
    else:
        resolve = paid_transport.resolve_answer_key

        async def revoke_during_resolution(*args):
            found = await resolve(*args)
            await revoke()
            return found

        monkeypatch.setattr(paid_transport, "resolve_answer_key", revoke_during_resolution)

    failed = await worker.run_once(db, run.id)
    assert failed and failed.status == "failed"
    assert await db.scalar(select(Attempt)) is None
    assert await db.scalar(select(ChargeLink)) is None
