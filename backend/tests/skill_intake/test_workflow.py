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
    assert evidence.plan()["inspection"]["decision_digest"] == proof["decision_digest"]
    assert files(skill) == [("SKILL.md", TEXT["content"].encode())]
    (tmp_path / skill.storage_path).write_text("changed")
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
