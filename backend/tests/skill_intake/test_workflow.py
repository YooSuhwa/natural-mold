import os
from uuid import UUID

import pytest

from app.config import settings
from app.exceptions import AppError
from app.jobs.worker import Worker
from app.models.organization import Tenant
from app.models.skill import Skill
from app.skills.intake import policy, scanner, workflow
from app.skills.intake.evidence import files, verify
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.sqlite_test_engine import TestSession

ROOT = "/api/skill-intakes"
KEY = {"Idempotency-Key": "unit"}
TEXT = {
    "name": "memo",
    "description": "한글 메모",
    "content": "---\nname: memo\ndescription: 한글 메모\n---\n메모를 정리하세요.",
}


async def setup(db, client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(settings, "skill_inspector_image", "")
    from app.dependencies import CurrentUser
    from tests.authz.unit_scope_fixture import ensure_unit_scope

    await ensure_unit_scope(
        db,
        CurrentUser(id=TEST_USER_ID, email="user@example.org", name="Member", is_super_user=False),
    )
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    tenant.settings = {**tenant.settings, "skill_intake": {"mode": "enforce"}}
    await db.commit()


async def run_job():
    worker = Worker(maker=TestSession, types=(workflow.JOB,), concurrency=1)
    assert await worker.run_once() == 1
    await worker.drain()


async def safe(root, profile):
    local = scanner.local_rules(root, profile)
    return {
        **local,
        "complete": True,
        "execution_successful": True,
        "score": 0,
        "recommendation": "SAFE",
        "findings": local["l2"],
    }


async def test_replay_tamper_and_rescan(client, db, tmp_path, monkeypatch):
    await setup(db, client, monkeypatch, tmp_path)
    if os.getenv("D_SCAN_IMAGE"):
        monkeypatch.setattr(settings, "skill_inspector_image", os.environ["D_SCAN_IMAGE"])
    else:
        monkeypatch.setattr(scanner, "scan", safe)
    result = await client.post(ROOT + "/text", headers=KEY, json=TEXT)
    assert result.status_code == 202, result.text
    url = ROOT + "/" + result.json()["id"]
    assert (await client.post(ROOT + "/text", headers=KEY, json=TEXT)).json()[
        "id"
    ] == result.json()["id"]
    assert (
        await client.post(ROOT + "/text", headers=KEY, json={**TEXT, "name": "other"})
    ).status_code == 409
    await run_job()
    view = (await client.get(url)).json()
    assert view["state"] == "ready", view
    proof = {k: view[k] for k in ("report_digest", "decision_digest")}
    wrong = {**proof, "decision_digest": "f" * 64}
    assert (await client.post(url + "/commit", headers=KEY, json=wrong)).status_code == 409
    result = await client.post(url + "/commit", headers=KEY, json=proof)
    assert result.status_code == 201, result.text
    assert (await client.post(url + "/commit", headers=KEY, json=proof)).json() == result.json()
    skill = await db.get(Skill, UUID(result.json()["skill_id"]))
    ctx = unit_context(TEST_USER_ID)
    evidence = await verify(db, ctx, skill, required=True)
    assert evidence is not None
    assert evidence.intake_id == UUID(view["id"])
    assert evidence.expires_at > workflow.now()
    assert evidence.hold_state == "active"
    assert evidence.version_pin == str(skill.current_revision_id)
    assert evidence.plan()["inspection"]["decision_digest"] == proof["decision_digest"]
    assert files(skill) == [("SKILL.md", TEXT["content"].encode())]
    content = f"/api/skills/{skill.id}/content"
    assert (await client.get(content)).json()["content"] == TEXT["content"]
    (tmp_path / skill.storage_path).write_text("changed")
    denied = await client.get(content)
    assert denied.status_code == 409 and "changed" not in denied.text
    with pytest.raises(AppError, match="검사"):
        await verify(db, ctx, skill, required=True)


async def test_cancel_and_unavailable(client, db, tmp_path, monkeypatch):
    await setup(db, client, monkeypatch, tmp_path)
    response = await client.post(ROOT + "/text", headers=KEY, json=TEXT)
    url = ROOT + "/" + response.json()["id"]
    await run_job()
    view = (await client.get(url)).json()
    assert view["state"] == "retry_required", view
    assert view["allowed_actions"] == ["retry", "cancel"]
    assert (await client.delete(url)).status_code == 204
    assert (await client.post(url + "/retry", headers=KEY)).status_code == 409
    assert not list(tmp_path.rglob("SKILL.md"))


def test_block_after_first_200():
    report = {
        "findings": [{"rule_id": "MR1", "severity": "LOW"}] * 200
        + [{"rule_id": "TT3", "severity": "LOW"}],
        "complete": False,
        "execution_successful": False,
        "recommendation": "UNKNOWN",
        "scripts": 0,
        "shell": 0,
        "network": False,
        "score": 0,
    }
    result = policy.decide(policy.Policy(), report, {"source": "text"})
    assert result["decision"] == "block" and "TT3" in result["decision_reasons"]


async def test_market_disallows_old_path_and_pins_version(client, db, tmp_path, monkeypatch):
    from tests.test_marketplace_install import _make_published_skill_item

    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(scanner, "scan", safe)
    item, ver = await _make_published_skill_item(
        db, storage_path=tmp_path / "marketplace-versions" / "v1"
    )
    await db.commit()
    legacy = await client.post(f"/api/marketplace/items/{item.id}/install", json={})
    assert legacy.status_code == 409, legacy.text
    result = await client.post(
        ROOT + "/marketplace",
        headers=KEY,
        json={"item_id": str(item.id), "version_id": str(ver.id)},
    )
    assert result.status_code == 202, result.text
    url = ROOT + "/" + result.json()["id"]
    await run_job()
    view = (await client.get(url)).json()
    assert view["state"] == "ready", view
    proof = {k: view[k] for k in ("report_digest", "decision_digest")}
    result = await client.post(url + "/commit", headers=KEY, json=proof)
    assert result.status_code == 201, result.text
    assert result.json()["marketplace_installation_id"] != result.json()["installation_id"]


def test_cli_214_identifiers_and_locations_without_source_text():
    import json

    local = {"l2": [], "missing_checks": [], "scripts": 0, "shell": 0, "network": False}
    doc = {
        "metadata": {"skillspector_version": "2.14.0", "llm_requested": False},
        "risk_assessment": {"score": 32, "recommendation": "CAUTION"},
        "analysis_completeness": {"execution_successful": True, "is_complete": True},
        "execution_successful": True,
        "issues": [
            {
                "id": "AE1",
                "location": {"file": "SKILL.md", "start_line": 32, "end_line": 32},
                "severity": "HIGH",
                "confidence": 1.0,
                "code_snippet": "never retain",
            }
        ],
    }
    report = scanner.normalize(json.dumps(doc).encode(), 0, local)
    finding = report["findings"][0]
    assert (finding["rule_id"], finding["file"], finding["start_line"]) == ("AE1", "SKILL.md", 32)
    assert "never retain" not in json.dumps(report)
    assert policy.decide(policy.Policy(), report, {"source": "existing"})["decision"] == "confirm"


async def test_read_and_model_refuse_changed_mount():
    from unittest.mock import AsyncMock

    from app.agent_runtime.lease_middleware_policy import unsupported_middleware
    from app.agent_runtime.skill_evidence_guard import SkillEvidenceGuard

    verify_mount = AsyncMock(side_effect=[None, PermissionError, PermissionError])
    guard = SkillEvidenceGuard(verify_mount)
    assert unsupported_middleware([guard]) is None
    handler = AsyncMock(return_value="read")
    assert await guard.awrap_tool_call("read_file", handler) == "read"
    with pytest.raises(PermissionError):
        await guard.awrap_tool_call("read_file", handler)
    with pytest.raises(PermissionError):
        await guard.awrap_model_call("model", handler)
    handler.assert_awaited_once_with("read_file")


async def test_overlapping_scans_keep_independent_decisions(client, db, tmp_path, monkeypatch):
    await setup(db, client, monkeypatch, tmp_path)
    calls = []

    async def scan(root, profile):
        calls.append(root)
        return await safe(root, profile)

    monkeypatch.setattr(scanner, "scan", scan)
    first, second = [
        ROOT
        + "/"
        + (await client.post(ROOT + "/text", headers={"Idempotency-Key": key}, json=TEXT)).json()[
            "id"
        ]
        for key in ("original", "overlap")
    ]
    assert first != second
    await run_job()
    await run_job()
    a, b = [(await client.get(url)).json() for url in (first, second)]
    assert a["state"] == b["state"] == "ready"
    assert a["report_digest"] == b["report_digest"]
    assert a["decision_digest"] != b["decision_digest"]
    assert len(calls) == 1
    assert (await client.delete(first)).status_code == 204
    assert (await client.get(second)).json()["state"] == "ready"


async def test_sweep_only_abandoned_directories(client, db, tmp_path, monkeypatch):
    import time
    from uuid import uuid4

    from app.skills.intake import maintenance

    await setup(db, client, monkeypatch, tmp_path)
    response = await client.post(ROOT + "/text", headers=KEY, json=TEXT)
    root = tmp_path / "tenants" / str(TEST_TENANT_ID) / "skill-intake"
    active = root / response.json()["id"]
    stale, fresh, unexpected = (root / name for name in (str(uuid4()), str(uuid4()), "other"))
    for path in (stale, fresh, unexpected):
        path.mkdir()
    old = time.time() - 86400
    for path in (active, stale, unexpected):
        os.utime(path, (old, old))
    assert await maintenance.sweep_abandoned(db) == 1
    assert not stale.exists()
    assert active.exists() and fresh.exists() and unexpected.exists()


async def test_platform_source_and_tenant_policy_are_independent(client, db, tmp_path, monkeypatch):
    from app.skills.intake import catalog
    from app.skills.package_hash import compute_package_tree_hash
    from tests.test_marketplace_install import _make_published_skill_item

    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(scanner, "scan", safe)
    monkeypatch.setattr(settings, "skill_inspector_image", "sha256:" + "d" * 64)
    root = tmp_path / "marketplace-versions" / "platform"
    item, version = await _make_published_skill_item(db, storage_path=root)
    version.content_hash = compute_package_tree_hash(root)
    item.is_system = True
    item.source_kind = "system_seed"
    item.visibility = "system"
    item.org_id = item.tenant_id = None
    await db.commit()
    data = {"item_id": str(item.id), "version_id": str(version.id)}
    assert (await client.post(ROOT + "/marketplace", headers=KEY, json=data)).status_code == 409
    assert await catalog.inspect_next(db)
    assert not await catalog.inspect_next(db)
    response = await client.post(ROOT + "/marketplace", headers=KEY, json=data)
    assert response.status_code == 202, response.text
    url = ROOT + "/" + response.json()["id"]
    await run_job()
    view = (await client.get(url)).json()
    assert view["state"] == "ready"
    (root / "extra.md").write_text("different")
    proof = {k: view[k] for k in ("report_digest", "decision_digest")}
    assert (await client.post(url + "/commit", headers=KEY, json=proof)).status_code == 409
    (root / "extra.md").unlink()
    result = await client.post(url + "/commit", headers=KEY, json=proof)
    assert result.status_code == 201, result.text
    skill = await db.get(Skill, UUID(result.json()["skill_id"]))
    ctx = unit_context(TEST_USER_ID)
    assert await verify(db, ctx, skill, required=True)
    record = await db.get(catalog.SkillCatalogVerdict, version.id)
    record.status = "held"
    await db.commit()
    with pytest.raises(AppError):
        await verify(db, ctx, skill, required=True)


async def test_retry_key_does_not_start_another_generation(client, db, tmp_path, monkeypatch):
    from app.models.skill_intake import SkillIntake

    await setup(db, client, monkeypatch, tmp_path)
    result = await client.post(ROOT + "/text", headers=KEY, json=TEXT)
    uid = UUID(result.json()["id"])
    url = f"{ROOT}/{uid}/retry"
    await run_job()
    before = await db.get(SkillIntake, uid)
    expires = before.expires_at
    headers = {"Idempotency-Key": "first-retry"}
    assert (await client.post(url, headers=headers)).status_code == 202
    assert (await client.post(url, headers=headers)).status_code == 202
    await run_job()
    replay = await client.post(url, headers=headers)
    assert replay.status_code == 202 and replay.json()["state"] == "retry_required"
    await db.refresh(before)
    assert before.generation == 2 and before.expires_at == expires
    assert (await client.post(url, headers={"Idempotency-Key": "second-retry"})).status_code == 202
    await db.refresh(before)
    assert before.generation == 3 and before.expires_at == expires


async def test_retry_action_follows_stop_and_restart(client, db, monkeypatch, tmp_path):
    await setup(db, client, monkeypatch, tmp_path)
    response = await client.post(ROOT + "/text", headers=KEY, json=TEXT)
    url = ROOT + "/" + response.json()["id"]
    await run_job()
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    for stopped in (True, False):
        tenant.settings = {
            **tenant.settings,
            "skill_intake": {"mode": "enforce", "stopped": stopped},
        }
        await db.commit()
        view = (await client.get(url)).json()
        assert view["state"] == "retry_required"
        assert view["retryable"] is not stopped
        assert view["allowed_actions"] == (["cancel"] if stopped else ["retry", "cancel"])
        assert (await client.post(url + "/retry", headers=KEY)).status_code == (
            409 if stopped else 202
        )
