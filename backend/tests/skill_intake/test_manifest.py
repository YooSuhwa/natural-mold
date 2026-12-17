import io
import zipfile

import pytest

from app.agent_runtime.skill_sandbox import read_skill_tree
from app.skills.package_hash import compute_package_tree_hash, digest_package_files
from app.skills.packager import PackageError, extract_package


def package(**files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("SKILL.md", "---\nname: demo\ndescription: hello\n---\nhello")
        for path, body in files.items():
            archive.writestr(path, body)
    return data.getvalue()


def test_t05_mount_matches_inspection(tmp_path):
    for name in ["z", "a", ".DS_Store", "tmp.swp"]:
        (tmp_path / name).write_text("data")
    mounted = read_skill_tree(tmp_path, 100)
    assert [path for path, _ in mounted] == ["a", "z"]
    assert digest_package_files(mounted) == compute_package_tree_hash(tmp_path)


@pytest.mark.parametrize("name", ["SKILL.MD", "dir/../a", "a\\b", "a//b", "e\u0301.md"])
def test_ambiguous_paths_rejected(tmp_path, name):
    with pytest.raises(PackageError):
        extract_package(package(**{name: "x", "é.md": "y"}), tmp_path)


def test_script_and_removal(tmp_path):
    info = extract_package(package(**{"a.MJS": "", "file~": "ignore"}), tmp_path)
    assert info.has_scripts and not (tmp_path / "file~").exists()


@pytest.mark.parametrize("legacy_skill_policy", [False, True], indirect=True)
async def test_no_generation_when_enabled(client, tmp_path, monkeypatch, legacy_skill_policy):
    from unittest.mock import AsyncMock

    from app.config import settings
    from app.services import skill_evaluation_set_preparation as prepare
    from app.skills.intake import scanner
    from tests.skill_intake.test_workflow import KEY, ROOT, run_job, safe

    generate = AsyncMock()
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(settings, "skill_evaluation_enabled", True)
    monkeypatch.setattr(prepare, "generate_skill_smoke_eval_payload", generate)
    result = await client.post("/api/skills/upload", files={"file": ("notes.zip", package())})
    if not legacy_skill_policy:
        assert result.status_code == 409 and result.json()["error"]["code"] == "intake_required"
        url = ROOT + "/" + result.json()["error"]["details"]["intake_id"]
        monkeypatch.setattr(scanner, "scan", safe)
        await run_job()
        view = (await client.get(url)).json()
        proof = {k: view[k] for k in ("report_digest", "decision_digest")}
        result = await client.post(url + "/commit", headers=KEY, json=proof)
    assert result.status_code == 201, result.text
    generate.assert_not_called()


async def test_late_binary_secret_leaves_no_storage(client, tmp_path, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    marker = b"sk-" + b"a" * 24
    body = package(**{"a.png": bytes(300000) + marker})
    result = await client.post("/api/skills/upload", files={"file": ("notes.zip", body)})
    assert result.status_code == 422 and marker not in result.content
    assert not list(tmp_path.rglob("SKILL.md"))
