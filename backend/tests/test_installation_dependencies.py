from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.models.marketplace import MarketplaceInstallation
from app.models.tool import Tool
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID
from tests.test_marketplace_install import _ensure_test_user, _make_published_skill_item
from tests.test_skills_api_regression import _skill_md


async def test_install_plan_blocks_pending_and_legacy_bypass(client, db, tmp_path, monkeypatch):
    from app.config import settings

    await _ensure_test_user(db)
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    item, version = await _make_published_skill_item(db, storage_path=tmp_path / "snapshot")
    version.payload = {**version.payload, "manifest_version": 2}
    await db.commit()
    root = f"/api/marketplace/items/{item.id}"
    token = {"client_request_id": str(uuid4())}
    initial = await client.post(root + "/install-plan", json=token)
    assert initial.status_code == 200, initial.text
    plan = initial.json()
    assert plan["dependencies"][0]["status"] == "inspection_required"
    duplicate = await client.post(root + "/install-plan", json=token)
    assert duplicate.json()["plan_id"] == plan["plan_id"]
    for data in ({}, {"plan_id": plan["plan_id"], "digest": plan["digest"], **token}):
        refused = await client.post(root + "/install", json=data)
        assert refused.status_code == 409, refused.text
    assert await db.scalar(select(MarketplaceInstallation)) is None


async def test_requirements_are_revisioned(client, db, tmp_path, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    response = await client.post(
        "/api/skills", json={"name": "Demo", "description": "demo", "content": _skill_md("demo")}
    )
    assert response.status_code == 201, response.text
    path = f"/api/skills/{response.json()['id']}/tool-requirements"
    old = await client.get(path)
    assert old.status_code == 200, old.text
    assert old.json()["requirements"] == []
    tool = Tool(
        id=uuid4(),
        user_id=TEST_USER_ID,
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        name="fixture",
        definition_key="research_search",
        parameters={},
    )
    db.add(tool)
    await db.commit()
    headers = {"If-Match": old.headers["etag"]}
    row = {
        "logical_key": "search.read",
        "kind": "tool",
        "target_id": str(tool.id),
        "operations": ["read"],
        "required": True,
        "exposure": "skill",
    }
    assert (await client.put(path, headers=headers, json={})).status_code == 422
    assert (
        await client.put(path, headers=headers, json={"requirements": [row, row]})
    ).status_code == 422
    changed = await client.put(path, headers=headers, json={"requirements": [row]})
    assert changed.status_code == 200, changed.text
    assert changed.json()["requirements"] == [row]
    assert changed.json()["revision_id"] != old.json()["revision_id"]
    assert (await client.put(path, json={"requirements": []}, headers=headers)).status_code == 409
    new = await client.put(
        path, json={"requirements": []}, headers={"If-Match": changed.headers["etag"]}
    )
    assert new.status_code == 200, new.text
    assert new.json()["requirements"] == []
    from app.models.installation_plan import SkillToolRequirement

    assert await db.get(SkillToolRequirement, (UUID(changed.json()["revision_id"]), "search.read"))


def test_common_t03_pending_never_activates():
    from datetime import UTC, datetime

    from app.exceptions import AppError
    from app.marketplace.intake_boundary import Intake, verify_locked
    from app.models.installation_plan import InstallationDependency

    receipt = Intake(
        plan_id=UUID("00000000-0000-4000-8000-000000000010"),
        intake_id=UUID("00000000-0000-4000-8000-000000000011"),
        required=True,
        hold_state="pending",
        status=202,
    )
    row = InstallationDependency(
        kind="skill", plan_id=receipt.plan_id, intake_id=receipt.intake_id, required=True
    )
    with pytest.raises(AppError) as blocked:
        verify_locked(row, receipt, datetime.now(UTC))
    assert blocked.value.code == "intake_required"
    assert row.marketplace_installation_id is None


def test_cycle_before_aggregation_and_shared_required():
    from app.exceptions import ValidationError
    from app.marketplace.dependency_plans import Edge, Manifest, Node, inspect_paths

    nodes = [
        Node(logical_key=k, kind="agent", version="a" * 64)
        for k in ("root", "left", "right", "shared")
    ]

    def edge(a, b, required=True):
        return Edge(parent=a, child=b, required=required, operations=("delegate",))

    edges = [
        edge("root", "left"),
        edge("root", "right", False),
        edge("left", "shared"),
        edge("right", "shared"),
    ]
    paths = inspect_paths(Manifest(nodes=nodes, edges=edges))
    assert {p.path: p.required for p in paths if p.status == "depth_exceeded"} == {
        "root/left/shared": True,
        "root/right/shared": False,
    }
    with pytest.raises(ValidationError) as cycle:
        inspect_paths(Manifest(nodes=nodes, edges=[*edges, edge("shared", "left")]))
    assert cycle.value.status == 422 and cycle.value.code == "delegation_cycle"


def test_identical_binding_groups_preserve_every_path_and_strongest_requirement():
    from app.marketplace.dependency_plans import Path, binding_groups

    paths = [
        Path(
            logical_key="issues",
            kind="mcp",
            version="a" * 64,
            path="root/" + parent + "/issues",
            required=parent == "direct",
            operations=(op,),
            status="binding_required",
        )
        for parent, op in (("skill", "read"), ("direct", "read"), ("child", "send"))
    ]
    groups = binding_groups(paths)
    assert len(groups) == 2
    assert groups[0].required and groups[0].paths == [paths[0].path, paths[1].path]
    assert not groups[1].required and groups[1].operations == ("send",)
    assert len(binding_groups([paths[0], paths[1].model_copy(update={"version": "b" * 64})])) == 2


def test_t03_malformed_locked_proof_is_not_an_approval():
    from datetime import UTC, datetime, timedelta

    from app.exceptions import AppError
    from app.marketplace.intake_boundary import Intake, verify_locked
    from app.models.installation_plan import InstallationDependency

    now = datetime.now(UTC)
    proof = Intake(
        plan_id=uuid4(),
        intake_id=uuid4(),
        required=True,
        hold_state="clear",
        status=201,
        installation_id=uuid4(),
        revision_id=uuid4(),
        expires_at=now + timedelta(minutes=1),
        report_digest="x",
        decision_digest="x",
    )
    row = InstallationDependency(
        kind="skill",
        plan_id=proof.plan_id,
        intake_id=proof.intake_id,
        required=True,
        installation_id=proof.installation_id,
        skill_revision_id=proof.revision_id,
        report_digest="x",
        decision_digest="x",
    )
    with pytest.raises(AppError):
        verify_locked(row, proof, now)


async def test_keep_current_does_not_advance_uninspected_version(client, db, tmp_path, monkeypatch):
    from app.config import settings
    from app.models.marketplace import MarketplaceVersion

    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    await _ensure_test_user(db)
    item, old = await _make_published_skill_item(db, storage_path=tmp_path / "one")
    await db.commit()
    source = f"/api/marketplace/items/{item.id}"
    first = await client.post(source + "/install", json={})
    assert first.status_code == 201, first.text
    installed = await db.get_one(MarketplaceInstallation, UUID(first.json()["id"]))
    installed.is_dirty = True
    new = MarketplaceVersion(
        id=uuid4(),
        item_id=item.id,
        version_label="0.2.0",
        version_number=2,
        resource_type="skill",
        payload_kind="skill_package",
        payload={**old.payload, "manifest_version": 2},
        storage_path=str(tmp_path / "two"),
        content_hash="a" * 64,
        size_bytes=512,
    )
    db.add(new)
    await db.flush()
    item.latest_version_id = new.id
    await db.commit()
    path = f"/api/marketplace/installations/{installed.id}/update"
    response = await client.post(path, json={"strategy": "keep_current"})
    assert response.status_code == 200, response.text
    await db.refresh(installed)
    assert installed.version_id == old.id and installed.is_dirty
    for strategy in ("overwrite", "install_new_copy"):
        result = await client.post(path, json={"strategy": strategy})
        assert result.status_code == 409, result.text
    await db.refresh(installed)
    assert installed.version_id == old.id and installed.is_dirty
