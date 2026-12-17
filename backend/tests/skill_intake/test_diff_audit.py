import io
import zipfile
from uuid import UUID

import pytest

from app.exceptions import AppError
from app.marketplace.publish_service import _snapshot_skill
from app.models.skill import Skill
from app.models.skill_revision import SkillRevision
from app.skills.intake import evidence, scanner
from app.skills.runtime_dict import to_runtime_dict
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.skill_intake.test_manifest import package
from tests.skill_intake.test_remaining import install
from tests.skill_intake.test_workflow import KEY, ROOT, TEXT, run_job, safe, setup


async def test_out_of_band_edit_cannot_rebind_old_revision(client, db, tmp_path, monkeypatch):
    skill = await install(db, client, tmp_path, monkeypatch)
    (tmp_path / skill.storage_path).write_text(TEXT["content"] + "\nchanged")
    path = f"/api/skills/{skill.id}"
    response = await client.post(path + "/inspection/rescan", headers={"Idempotency-Key": "audit"})
    if response.status_code == 202:
        await run_job()
    assert (await client.get(path + "/content")).status_code == 409
    assert response.status_code == 409


@pytest.mark.parametrize("mode", ["content", "list", "rollback"])
async def test_snapshot_is_bound_to_original_bytes(client, db, tmp_path, monkeypatch, mode):
    skill = await install(db, client, tmp_path, monkeypatch)
    rev = await db.get(SkillRevision, skill.current_revision_id)
    path = f"/api/skills/{skill.id}/revisions/{rev.id}"
    read = path + "/files/content?path=SKILL.md"
    assert (await client.get(read)).json()["content"] == TEXT["content"]
    with zipfile.ZipFile(tmp_path / rev.object_key, "w") as archive:
        archive.writestr("SKILL.md", TEXT["content"] + "\nunreviewed")
    if mode == "rollback":
        response = await client.post(path + "/rollback")
    else:
        response = await client.get(read if mode == "content" else path + "/files")
    assert response.status_code in (404, 409) and "unreviewed" not in response.text
    assert (tmp_path / skill.storage_path).read_text() == TEXT["content"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "changed"),
        ("description", "changed"),
        ("approval_default", {"mode": "allow"}),
        ("kind", "package"),
    ],
)
async def test_runtime_rejects_substituted_descriptor(
    client, db, tmp_path, monkeypatch, field, value
):
    skill = await install(db, client, tmp_path, monkeypatch)
    ctx = unit_context(TEST_USER_ID)
    proof = await evidence.verify(db, ctx, skill, required=True)
    raw = {**to_runtime_dict(skill), "inspection": proof.plan()}
    await evidence.guard_runtime(db, ctx, [raw])
    with pytest.raises(AppError):
        await evidence.guard_runtime(db, ctx, [{**raw, field: value}])


@pytest.mark.parametrize("mode", ["publish", "export"])
async def test_distribution_never_contains_excluded_files(client, db, tmp_path, monkeypatch, mode):
    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(scanner, "scan", safe)
    result = await client.post(ROOT, headers=KEY, files={"file": ("memo.skill", package())})
    url = ROOT + "/" + result.json()["id"]
    await run_job()
    view = (await client.get(url)).json()
    proof = {k: view[k] for k in ("report_digest", "decision_digest")}
    result = await client.post(url + "/commit", headers=KEY, json=proof)
    assert result.status_code == 201, result.text
    skill = await db.get(Skill, UUID(result.json()["skill_id"]))
    (tmp_path / skill.storage_path / "unreviewed.swp").write_text("unreviewed")
    if mode == "publish":
        dest = tmp_path / "published"
        await _snapshot_skill(skill, dest=dest)
        assert [p.name for p in dest.iterdir()] == ["SKILL.md"]
    else:
        result = await client.get(f"/api/skills/{skill.id}/export?include_evals=true")
        assert result.status_code == 200
        with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
            assert archive.namelist() == [f"{skill.slug}/SKILL.md"]
