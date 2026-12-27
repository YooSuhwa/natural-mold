from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.config import settings
from app.dependencies import CurrentUser
from app.models.audit_event import AuditEvent
from app.models.organization import Tenant, TenantRoleGrant
from app.models.skill_evaluation import SkillEvaluationRun
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.skills.intake import agent_policy, policy
from app.skills.intake.evidence import verify
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, ensure_unit_scope, unit_context
from tests.conftest import TEST_USER_ID, override_get_current_user
from tests.login_fixture import fixture_access, fixture_csrf
from tests.skill_intake.test_evaluation import _install_for_evaluation

BASE = f"/api/tenants/{TEST_TENANT_ID}/guardrails"
PATH = f"{BASE}/skill-agent-evaluation"
KEY = agent_policy.SETTING


async def make_admin(db):
    db.add(TenantRoleGrant(user_id=TEST_USER_ID, tenant_id=TEST_TENANT_ID, role="admin"))
    await db.commit()


async def save(client, enabled, current):
    return await client.put(
        PATH, headers={"If-Match": current.headers["etag"]}, json={"enabled": enabled}
    )


async def test_company_member_reads_admin_writes_with_csrf_and_audit(db, raw_client):
    member = CurrentUser(id=TEST_USER_ID, email="company@example.org", name="Member")
    await ensure_unit_scope(db, member)
    other = uuid4()
    db.add(Tenant(id=other, name="Other", slug="other", secrets_namespace=f"tenants/{other}"))
    await db.commit()
    raw_client.cookies.set(settings.cookie_name_access, await fixture_access(TEST_USER_ID))
    csrf = fixture_csrf(TEST_USER_ID)
    raw_client.cookies.set(settings.cookie_name_csrf, csrf)
    raw_client.headers["X-CSRF-Token"] = csrf
    current = await raw_client.get(PATH)
    assert current.status_code == 200, current.text
    assert current.json() == {"enabled": True, "revision": 0, "invalid": False}
    assert (await save(raw_client, False, current)).status_code == 403
    await make_admin(db)
    foreign = PATH.replace(str(TEST_TENANT_ID), str(other))
    assert (await raw_client.get(foreign)).status_code == 404
    off = {"enabled": False}
    headers = {"If-Match": current.headers["etag"]}
    assert (await raw_client.put(foreign, headers=headers, json=off)).status_code == 404
    del raw_client.headers["X-CSRF-Token"]
    denied = await save(raw_client, False, current)
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "csrf_mismatch"
    raw_client.headers["X-CSRF-Token"] = csrf
    assert (await raw_client.put(PATH, json=off)).status_code == 428
    for data in ({"enabled": "false"}, {"enabled": 0}, {**off, "revision": 4}, {}):
        assert (await raw_client.put(PATH, headers=headers, json=data)).status_code == 422
    saved = await save(raw_client, False, current)
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"enabled": False, "revision": 1, "invalid": False}
    assert (await save(raw_client, True, current)).status_code == 412
    unchanged = await save(raw_client, False, saved)
    assert unchanged.json() == saved.json()
    assert unchanged.headers["etag"] == saved.headers["etag"]
    audit = (
        await db.scalars(
            select(AuditEvent).filter_by(action="skill_agent_evaluation.policy_changed")
        )
    ).one()
    assert audit.actor_user_id == TEST_USER_ID and audit.tenant_id == TEST_TENANT_ID
    assert audit.target_id == str(TEST_TENANT_ID) and audit.outcome == "success"
    assert audit.event_metadata == {"before": current.json(), "after": saved.json()}
    assert KEY not in (await db.get_one(Tenant, other)).settings


@pytest.mark.parametrize("invalid", [{"revision": 9, "enabled": "yes"}, None])
async def test_invalid_policy_can_be_repaired_without_affecting_other_settings(db, client, invalid):
    await ensure_unit_scope(db, await override_get_current_user())
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    preserved = {**tenant.settings, "skill_intake": {"version": 4, "evaluation_enabled": False}}
    tenant.settings = {**preserved, KEY: invalid}
    await make_admin(db)
    current = await client.get(PATH)
    assert current.json()["invalid"] and not current.json()["enabled"]
    repair = await save(client, False, current)
    assert repair.status_code == 200 and not repair.json()["invalid"]
    assert repair.json()["revision"] > 9 and not repair.json()["enabled"]
    enabled = await save(client, True, repair)
    assert enabled.json()["revision"] == repair.json()["revision"] + 1
    await db.refresh(tenant)
    assert tenant.settings == {
        **preserved,
        KEY: {"revision": enabled.json()["revision"], "enabled": True},
    }
    assert not (await policy.current(db, TEST_TENANT_ID)).evaluation_enabled
    updated = await client.put(
        BASE + "/skill-intake",
        headers={"If-Match": enabled.headers["etag"]},
        json={"scripts": "review"},
    )
    assert updated.status_code == 200, updated.text
    assert (await client.get(PATH)).json() == enabled.json()


async def test_answer_approval_quote_and_queue_survive_company_agent_changes(
    db, client, tmp_path, monkeypatch
):
    skill = await _install_for_evaluation(db, client, tmp_path, monkeypatch)
    await make_admin(db)
    ctx = unit_context(TEST_USER_ID)
    approval = await verify(db, ctx, skill, required=True)
    assert approval is not None
    rules = await policy.current(db, ctx.tenant_id)
    path = f"/api/skills/{skill.id}/evaluations"
    created = await client.post(path, json={"name": "memo", "evals": [{"input": "a"}]})
    assert created.status_code == 201, created.text
    path += "/" + created.json()["id"]
    options = {"version": 2, "trigger_enabled": False, "baseline_comparison": False}

    async def estimate():
        response = await client.post(path + "/estimate", json=options)
        assert response.status_code == 200, response.text
        return response.json()

    first = await estimate()
    current = await client.get(PATH)
    off = await save(client, False, current)
    assert off.json()["revision"] == 1
    await estimate()
    monkeypatch.setattr(
        "app.routers.skill_evaluations.skill_evaluation_worker", SkillEvaluationWorker()
    )
    queued = await client.post(
        path + "/runs",
        json={
            **options,
            "quote_id": first["quote_id"],
            "expires_at": first["expires_at"],
            "budget_usd": first["maximum_usd"],
            "paid_consent": True,
            "external_consent": True,
        },
    )
    assert queued.status_code == 201, queued.text
    run = await db.get_one(SkillEvaluationRun, UUID(queued.json()["id"]))
    assert run.kind == "answer" and run.status == "queued"
    config = run.run_config
    on = await save(client, True, off)
    assert on.json()["revision"] == 2
    await estimate()
    tenant = await db.get_one(Tenant, TEST_TENANT_ID, populate_existing=True)
    tenant.settings = {**tenant.settings, KEY: {"enabled": "no"}}
    await db.commit()
    await estimate()
    await db.refresh(run)
    assert run.status == "queued" and run.run_config == config
    assert await policy.current(db, ctx.tenant_id) == rules
    assert await verify(db, ctx, skill, required=True) == approval
