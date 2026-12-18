import os
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.config import settings
from app.marketplace.installation_pins import resource_version
from app.models.installation_plan import InstallationDependency
from app.models.marketplace import MarketplaceInstallation
from app.models.skill import Skill
from app.models.skill_intake import SkillInspection, SkillInstallation
from app.skills.intake import scanner
from tests.skill_intake.test_workflow import ROOT, run_job, safe, setup
from tests.test_marketplace_agent_blueprint import _make_agent_item
from tests.test_marketplace_install import _make_published_skill_item


def graph(version, children=()):
    version.payload = {
        **version.payload,
        "manifest_version": 2,
        "dependency_graph": {
            "nodes": [{"logical_key": "root", "kind": version.resource_type, "version": "a" * 64}]
            + [
                {"logical_key": key, "kind": kind, "version": pin} for key, kind, pin, _ in children
            ],
            "edges": [
                {"parent": "root", "child": key, "required": required, "operations": ["read"]}
                for key, _, _, required in children
            ],
        },
    }


async def plan(client, item, version, bindings=None, exclude=None, previous=None):
    url = f"/api/marketplace/items/{item.id}/install-plan"
    data = {
        "version_id": str(version.id),
        "client_request_id": str(uuid4()),
        "excluded_paths": exclude or [],
        "bindings": bindings or {},
        "installation_id": previous,
    }
    result = await client.post(url, json=data)
    assert result.status_code == 200, result.text
    view = result.json()
    assert view["enabled"]
    return {k: view[k] for k in ("plan_id", "digest", "client_request_id", "bindings")} | {
        "excluded_paths": data["excluded_paths"],
        "consents": [p["path"] for p in view["dependencies"] if p["status"] != "excluded"],
    }


async def receive(client, item, version, review, mode="reuse_or_update", previous=None):
    source = {
        "item_id": str(item.id),
        "version_id": str(version.id),
        "review": review,
        "install_mode": mode,
        "installation_id": previous,
    }
    key = {"Idempotency-Key": str(uuid4())}
    result = await client.post(ROOT + "/marketplace", json=source, headers=key)
    assert result.status_code == 202, result.text
    repeated = await client.post(ROOT + "/marketplace", json=source, headers=key)
    assert repeated.status_code == 202 and repeated.json()["id"] == result.json()["id"], (
        repeated.text
    )
    url = ROOT + "/" + result.json()["id"]
    await run_job()
    view = (await client.get(url)).json()
    assert view["state"] == "ready", view
    proof = {k: view[k] for k in ("decision_digest", "report_digest")} | {"confirmed": True}
    return url + "/commit", proof


async def commit(client, request):
    url, proof = request

    async def send():
        return await client.post(url, json=proof, headers={"Idempotency-Key": "confirm"})

    response = await send()
    assert response.status_code == 201, response.text
    again = await send()
    assert again.status_code == 201 and again.json() == response.json()
    return response.json()


async def skill_item(db, client, monkeypatch, tmp_path):
    await setup(db, client, monkeypatch, tmp_path)
    if image := os.getenv("D_SCAN_IMAGE"):
        monkeypatch.setattr(settings, "skill_inspector_image", image)
    else:
        monkeypatch.setattr(scanner, "scan", safe)
    item, version = await _make_published_skill_item(
        db, storage_path=tmp_path / "marketplace-versions" / "v1"
    )
    graph(version)
    await db.commit()
    return item, version


async def test_inspected_skill_dependency_and_replay(client, db, tmp_path, monkeypatch):
    item, version = await skill_item(db, client, monkeypatch, tmp_path)
    review = await plan(client, item, version)
    req = await receive(client, item, version, review)
    result = await commit(client, req)
    root = await db.get_one(InstallationDependency, (UUID(review["plan_id"]), "root", "root"))
    assert str(root.installation_id) == result["installation_id"]
    assert str(root.marketplace_installation_id) == result["marketplace_installation_id"]
    assert root.installation_id != root.marketplace_installation_id
    assert root.intake_id and root.inspection_id and root.version_pin
    assert (
        root.report_digest == req[1]["report_digest"]
        and root.decision_digest == req[1]["decision_digest"]
    )
    skill = await db.get_one(Skill, UUID(result["skill_id"]))
    agent, spec = await _make_agent_item(db)
    pin = resource_version("skill", skill)
    graph(spec, [("memo", "skill", pin, True), ("extra", "skill", pin, False)])
    await db.commit()
    url = f"/api/marketplace/items/{agent.id}/install"
    approve = await plan(client, agent, spec, {"root/memo": str(skill.id)}, ["root/extra"])
    for body in (
        {**approve, "consents": ["root"]},
        {**approve, "excluded_paths": []},
        {**approve, "bindings": {}},
    ):
        assert (await client.post(url, json=body)).status_code == 409
    accepted = await client.post(url, json=approve)
    assert accepted.status_code == 201, accepted.text
    repeated = await client.post(url, json=approve)
    assert repeated.status_code == 201 and repeated.json()["id"] == accepted.json()["id"]
    child = await db.get_one(
        InstallationDependency, (UUID(approve["plan_id"]), "root/memo", "memo")
    )
    assert (
        child.intake_id == root.intake_id
        and child.reused
        and child.installation_id == root.installation_id
    )
    assert len((await db.scalars(select(MarketplaceInstallation))).all()) == 2


@pytest.mark.parametrize("reason", ["hold", "expiry", "version", "off"])
async def test_revoked_before_commit(client, db, tmp_path, monkeypatch, reason):
    item, version = await skill_item(db, client, monkeypatch, tmp_path)
    review = await plan(client, item, version)
    request = await receive(client, item, version, review)
    if reason == "version":
        version.content_hash = "e" * 64
    elif reason == "off":
        monkeypatch.setattr(settings, "tool_installation_v2", False)
    else:
        inspection = (await db.scalars(select(SkillInspection))).one()
        if reason == "expiry":
            inspection.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        else:
            inspection.fingerprint = "0" * 64
    await db.commit()
    response = await client.post(request[0], json=request[1], headers={"Idempotency-Key": "stale"})
    assert response.status_code == 409, response.text
    assert not await db.scalar(select(SkillInstallation))
    assert not await db.scalar(select(MarketplaceInstallation))


@pytest.mark.parametrize("mode", ["overwrite_existing", "new_copy", "reuse_or_update"])
async def test_market_install_update_and_reuse(client, db, tmp_path, monkeypatch, mode):
    item, version = await skill_item(db, client, monkeypatch, tmp_path)
    first = await commit(
        client, await receive(client, item, version, await plan(client, item, version))
    )
    previous = first["marketplace_installation_id"]
    review = await plan(client, item, version, previous=previous)
    repeated = await commit(client, await receive(client, item, version, review, mode, previous))
    assert (repeated["skill_id"] == first["skill_id"]) == (mode != "new_copy")
    assert (repeated["revision_id"] == first["revision_id"]) == (mode == "reuse_or_update")


@pytest.mark.parametrize("change", ["auth_needed", "rotate", "unplug", "none"])
async def test_account_rechecked_under_the_plan_lock(client, db, tmp_path, monkeypatch, change):
    from app.authz.tool_definitions import DefinitionPin
    from app.models.credential import Credential
    from app.models.tool import Tool
    from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
    from tests.conftest import TEST_USER_ID

    await setup(db, client, monkeypatch, tmp_path)
    scope = {"org_id": TEST_ORG_ID, "tenant_id": TEST_TENANT_ID, "user_id": TEST_USER_ID}
    credential = Credential(
        **scope,
        id=uuid4(),
        definition_key="srt_account",
        name="sample",
        data_encrypted="opaque",
        key_id="kv1",
        field_keys=[],
        status="active",
    )
    db.add(credential)
    await db.flush()
    tool = Tool(
        **scope,
        id=uuid4(),
        name="example",
        definition_key="research_search",
        parameters={},
        credential_id=credential.id,
    )
    db.add(tool)
    await db.flush()
    item, version = await _make_agent_item(db)
    graph(
        version,
        [("lookup", "tool", DefinitionPin.function(TEST_TENANT_ID, tool, True).version, True)],
    )
    await db.commit()
    url = f"/api/marketplace/items/{item.id}/install"
    review = await plan(client, item, version, {"root/lookup": str(tool.id)})
    if change == "auth_needed":
        credential.status = "auth_needed"
    elif change == "rotate":
        credential.updated_at += timedelta(seconds=1)
    elif change == "unplug":
        tool.credential_id = None
    await db.commit()
    result = await client.post(url, json={**review, "install_mode": "new_copy"})
    if change == "none":
        assert result.status_code == 201, result.text
        again = await client.post(url, json={**review, "install_mode": "new_copy"})
        assert again.status_code == 201 and result.json()["id"] == again.json()["id"]
        assert len((await db.scalars(select(MarketplaceInstallation))).all()) == 1
        from app.models.audit_event import AuditEvent

        audits = await db.scalars(
            select(AuditEvent).where(AuditEvent.action == "marketplace.install")
        )
        assert len(audits.all()) == 1
        changed = await client.post(url, json={**review, "install_mode": "overwrite_existing"})
        assert changed.status_code == 409
    else:
        assert result.status_code == 409, result.text
        assert not await db.scalar(select(MarketplaceInstallation))


async def test_policy_off_cannot_skip_reviewed_intake(client, db, tmp_path, monkeypatch):
    item, version = await skill_item(db, client, monkeypatch, tmp_path)
    review = await plan(client, item, version)
    monkeypatch.setattr(settings, "tool_installation_v2", False)
    source = {"item_id": str(item.id), "version_id": str(version.id)}
    for body in (source, {**source, "review": review}):
        result = await client.post(
            ROOT + "/marketplace", json=body, headers={"Idempotency-Key": str(uuid4())}
        )
        assert result.status_code == 409, result.text
    assert not await db.scalar(select(MarketplaceInstallation))
    monkeypatch.setattr(settings, "tool_installation_v2", True)
    result = await commit(client, await receive(client, item, version, review))
    assert result["marketplace_installation_id"]


async def test_new_revision_does_not_inherit_a_removed_tool(client, db, tmp_path, monkeypatch):
    from app.authz.tool_definitions import DefinitionPin
    from app.models.installation_plan import SkillToolRequirement
    from app.models.marketplace import MarketplaceVersion
    from app.models.tool import Tool
    from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
    from tests.conftest import TEST_USER_ID

    item, version = await skill_item(db, client, monkeypatch, tmp_path)
    tool = Tool(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        id=uuid4(),
        name="queries",
        definition_key="research_search",
        parameters={},
    )
    db.add(tool)
    await db.flush()
    graph(
        version,
        [("query", "tool", DefinitionPin.function(TEST_TENANT_ID, tool, True).version, True)],
    )
    await db.commit()
    review = await plan(client, item, version, {"root/query": str(tool.id)})
    installed = await commit(client, await receive(client, item, version, review))
    old = UUID(installed["revision_id"])
    assert await db.get(SkillToolRequirement, (old, "query"))
    updated = MarketplaceVersion(
        id=uuid4(),
        item_id=item.id,
        resource_type="skill",
        version_label="0.2.0",
        version_number=2,
        payload_kind=version.payload_kind,
        storage_path=version.storage_path,
        payload={**version.payload, "version": "0.2.0"},
        content_hash="7" * 64,
        size_bytes=version.size_bytes,
        execution_profile=version.execution_profile,
    )
    graph(updated)
    db.add(updated)
    await db.flush()
    item.latest_version_id = updated.id
    await db.commit()
    prior = installed["marketplace_installation_id"]
    follow = await plan(client, item, updated, previous=prior)
    result = await commit(
        client, await receive(client, item, updated, follow, "overwrite_existing", prior)
    )
    assert result["marketplace_installation_id"] == prior
    new = UUID(result["revision_id"])
    assert new != old and await db.get(SkillToolRequirement, (old, "query"))
    assert not await db.get(SkillToolRequirement, (new, "query"))


async def test_reviewed_skill_held_between_plan_and_activation(client, db, tmp_path, monkeypatch):
    item, version = await skill_item(db, client, monkeypatch, tmp_path)
    result = await commit(
        client, await receive(client, item, version, await plan(client, item, version))
    )
    skill = await db.get_one(Skill, UUID(result["skill_id"]))
    agent, spec = await _make_agent_item(db)
    graph(spec, [("memo", "skill", resource_version("skill", skill), True)])
    await db.commit()
    approval = await plan(client, agent, spec, {"root/memo": str(skill.id)})
    link = await db.get_one(SkillInstallation, UUID(result["installation_id"]))
    link.hold_state = "pending"
    await db.commit()
    response = await client.post(f"/api/marketplace/items/{agent.id}/install", json=approval)
    assert response.status_code == 409, response.text
    assert len((await db.scalars(select(MarketplaceInstallation))).all()) == 1
