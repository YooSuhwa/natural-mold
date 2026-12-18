from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.exceptions import AppError
from app.models.notification import Notification
from app.models.organization import Tenant, TenantRoleGrant
from app.models.skill import Skill
from app.models.skill_revision import SkillRevision
from app.skills.intake import evidence, maintenance, scanner, workflow
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.skill_intake.test_workflow import KEY, ROOT, TEXT, run_job, safe, setup


async def install(db, client, tmp_path, monkeypatch, **rules):
    await setup(db, client, monkeypatch, tmp_path)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    tenant.settings = {**tenant.settings, "skill_intake": {"mode": "enforce", **rules}}
    await db.commit()
    monkeypatch.setattr(scanner, "scan", safe)
    url = ROOT + "/" + (await client.post(ROOT + "/text", headers=KEY, json=TEXT)).json()["id"]
    await run_job()
    view = (await client.get(url)).json()
    proof = {k: view[k] for k in ("report_digest", "decision_digest")}
    result = await client.post(url + "/commit", headers=KEY, json=proof)
    assert result.status_code == 201, result.text
    return await db.get(Skill, UUID(result.json()["skill_id"]))


@pytest.mark.parametrize(
    ("auto_hold", "scheduled", "decision", "grace"),
    [
        (False, True, "confirm", True),
        (True, True, "confirm", False),
        (False, False, "confirm", False),
        (False, True, "block", False),
        (False, True, "retry", False),
    ],
)
async def test_only_scheduled_caution_can_defer(
    client, db, tmp_path, monkeypatch, auto_hold, scheduled, decision, grace
):
    skill = await install(db, client, tmp_path, monkeypatch, rescan_auto_hold=auto_hold)
    ctx = unit_context(TEST_USER_ID)
    original = await evidence.verify(db, ctx, skill, required=True)

    async def changed(root, profile):
        report = await safe(root, profile)
        report.update(score=31, recommendation="CAUTION")
        if decision == "block":
            report["findings"] = [{"rule_id": "TT3", "severity": "HIGH", "file": "SKILL.md"}]
        if decision == "retry":
            report["complete"] = False
        return report

    monkeypatch.setattr(scanner, "scan", changed)
    pending = await workflow.submit(db, ctx, "renewal", "existing", skill, scheduled=scheduled)
    await run_job()
    await db.refresh(pending)
    if grace:
        deferred = await evidence.verify(db, ctx, skill, required=True)
        assert deferred == original
        assert deferred is not None and original is not None
        assert deferred.hold_state == "grace" and original.hold_state == "active"
        assert evidence.now() < deferred.expires_at <= original.expires_at
        view = (await client.get(f"/api/skills/{skill.id}/inspection")).json()
        assert view["grace_until"] and view["hold_state"] == "grace"
        later = evidence.now() + timedelta(hours=24)
        monkeypatch.setattr(evidence, "now", lambda: later)
    with pytest.raises(AppError):
        await evidence.verify(db, ctx, skill, required=True)


async def test_original_hold_notifies_only_affected_company(client, db, tmp_path, monkeypatch):
    from app.dependencies import CurrentUser
    from app.skills.intake import catalog
    from tests.authz.unit_scope_fixture import ensure_unit_scope

    skill = await install(db, client, tmp_path, monkeypatch)
    uid = uuid4()
    await ensure_unit_scope(db, CurrentUser(id=uid, email="admin@example.test", name="admin"))
    db.add(TenantRoleGrant(user_id=uid, tenant_id=TEST_TENANT_ID, role="admin"))
    skill.is_system = True
    version = uuid4()
    await db.commit()
    await catalog.notify_affected(db, version, "held")
    assert not await db.scalar(select(Notification).filter_by(kind="skill.inspection"))
    from tests.test_marketplace_install import _make_published_skill_item

    item, ver = await _make_published_skill_item(
        db, storage_path=tmp_path / "marketplace-versions" / "v1"
    )
    skill.source_marketplace_version_id = ver.id
    await db.commit()
    for _ in range(2):
        await catalog.notify_affected(db, ver.id, "held")
    rows = list(await db.scalars(select(Notification).filter_by(kind="skill.inspection")))
    assert {r.user_id for r in rows} == {uid, TEST_USER_ID}
    assert len(rows) == 2 and all(TEXT["name"] not in str(r.payload) for r in rows)


async def test_revision_archive_does_not_guess(client, db, tmp_path, monkeypatch):
    skill = await install(db, client, tmp_path, monkeypatch)
    rev = await db.get(SkillRevision, skill.current_revision_id)
    skill.current_revision_id = None
    await db.commit()
    assert await maintenance.inventory_revisions(db) == 1
    await db.refresh(rev)
    assert rev.metadata_json["intake_archive"]["state"] == "preserved"
    (tmp_path / rev.object_key).unlink()
    assert await maintenance.inventory_revisions(db, refresh=True) == 1
    await db.refresh(rev)
    assert rev.metadata_json["intake_archive"]["state"] == "recovery_required"


async def test_admin_can_retry_failed_scan_without_seeing_content(
    client, db, tmp_path, monkeypatch
):
    await setup(db, client, monkeypatch, tmp_path)
    data = await client.post(ROOT + "/text", headers=KEY, json=TEXT)
    await run_job()
    uid = data.json()["id"]
    path = f"/api/tenants/{TEST_TENANT_ID}/guardrails/skill-intake/operations"
    assert (await client.get(path)).status_code in (403, 404)
    db.add(TenantRoleGrant(user_id=TEST_USER_ID, tenant_id=TEST_TENANT_ID, role="admin"))
    await db.commit()
    result = await client.get(path)
    assert result.status_code == 200, result.text
    assert result.json()["failures"] == 1 and TEXT["name"] not in result.text
    monkeypatch.setattr(scanner, "scan", safe)
    assert (await client.post(path + "/" + uid + "/retry", headers=KEY)).status_code == 202
    await run_job()
    assert (await client.get(path)).json()["failures"] == 0
    assert (await client.get(ROOT + "/" + uid)).json()["state"] == "ready"


async def test_preview_and_stopped_recovery(client, db, tmp_path, monkeypatch):
    skill = await install(db, client, tmp_path, monkeypatch)
    path = f"/api/skills/{skill.id}/inspection"
    preview = (await client.get(path)).json()["keyword_preview"]
    assert all(item["input"] for item in preview)
    assert {item["expected_skill"] for item in preview} == {skill.slug, None}
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    tenant.settings = {**tenant.settings, "skill_intake": {"mode": "broken"}}
    db.add(TenantRoleGrant(user_id=TEST_USER_ID, tenant_id=TEST_TENANT_ID, role="admin"))
    await db.commit()
    path = f"/api/tenants/{TEST_TENANT_ID}/guardrails/skill-intake"
    current = await client.get(path)
    assert current.json()["invalid"] and current.json()["execution_stopped"]
    headers = {"If-Match": current.headers["etag"]}
    assert (await client.put(path, headers=headers, json={"mode": "enforce"})).status_code == 409
    repair = await client.put(
        path, headers=headers, json={"stopped": True, "execution_stopped": True}
    )
    assert repair.status_code == 200 and repair.json()["mode"] == "off"


def test_unresolved_inventory(tmp_path):
    (tmp_path / "package.json").write_text('{"dependencies":{"lib":"^1.2.3"}}')
    (tmp_path / "main.py").write_text('import os\nvalue = os.getenv("DEMO_NAME")')
    report = scanner.local_rules(tmp_path, {})
    assert report["environment"] == ["DEMO_NAME"]
    assert "unresolved_dependency" in report["missing_checks"]
    assert scanner.unresolved("pyproject.toml", '[project]\ndependencies=["sample>=2"]')
    assert not scanner.unresolved("requirements.txt", "sample==2.0.1 # pinned")


async def test_rescan_keeps_disabled_origin(client, db, tmp_path, monkeypatch):
    skill = await install(db, client, tmp_path, monkeypatch)
    db.add(TenantRoleGrant(user_id=TEST_USER_ID, tenant_id=TEST_TENANT_ID, role="admin"))
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    tenant.settings = {
        **tenant.settings,
        "skill_intake": {"version": 2, "mode": "enforce", "sources": ["existing"]},
    }
    await db.commit()
    path = f"/api/tenants/{TEST_TENANT_ID}/guardrails/skill-intake/operations"
    assert (await client.get(path)).json()["holds"] == 1
    ctx = unit_context(TEST_USER_ID)
    row = await workflow.submit(db, ctx, "new-check", "existing", skill)
    await run_job()
    await db.refresh(row)
    assert row.state == "blocked"
    assert (await workflow.view(db, row))["source"]["origin"] == "text"
    with pytest.raises(AppError):
        await evidence.verify(db, ctx, skill, required=True)
