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
    assert proof is not None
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


@pytest.mark.parametrize(
    "yaml_text",
    [
        "execution_profile: {timeout_seconds: true}",
        "execution_profile: {timeout_seconds: .nan}",
        "execution_profile: {timeout_seconds: 421}",
        'execution_profile: {requires_sandbox: "false"}',
        "execution_profile: {requires_network: true, requires_network: false}",
        "execution_profile: {entrypoint: ../run.py}",
        "tool_dependencies: [unknown]",
        "tool_dependencies: [tavily_search]\n"
        "execution_profile: {tool_dependencies: [research_search]}",
    ],
)
def test_malformed_declarations_fail_closed(tmp_path, yaml_text):
    from app.skills.staging import validate

    (tmp_path / "agents").mkdir()
    (tmp_path / "agents/moldy.yaml").write_text(yaml_text)
    with pytest.raises(AppError):
        validate(tmp_path)


@pytest.mark.parametrize("nested", [True, False])
def test_dependency_keeps_network_requirement(tmp_path, nested):
    from app.skills.staging import validate

    (tmp_path / "agents").mkdir()
    text = "tool_dependencies: [research_search]"
    (tmp_path / "agents/moldy.yaml").write_text(("execution_profile:\n  " if nested else "") + text)
    profile = validate(tmp_path)["execution_profile"]
    assert profile["tool_dependencies"] == ["research_search"]
    assert scanner.local_rules(tmp_path, profile)["network"]


async def test_savepoint_release_then_outer_rollback(db, tmp_path):
    from app.skills.staging import promote

    stage = tmp_path / "stage"
    dest = tmp_path / "result"
    stage.mkdir()
    async with db.begin_nested():
        promote(db, stage, dest)
    assert dest.is_dir()
    await db.rollback()
    assert not dest.exists()


async def test_github_checks_admission_before_request(db, client, monkeypatch, tmp_path):
    from app.authz import registration
    from app.skills.intake import github
    from tests.skill_intake.test_sources import prepare

    await prepare(db, client, monkeypatch, tmp_path)
    calls = []

    async def deny(*args):
        raise AppError("registration_denied", "등록할 수 없습니다.", 403)

    async def fetch(*args):
        calls.append(args)
        raise AppError("unexpected_request", "요청을 취소했습니다.", 403)

    monkeypatch.setattr(registration, "admit", deny)
    monkeypatch.setattr(github, "fetch", fetch)
    data = {"url": "https://github.com/sample/memo", "external_consent": True}
    result = await client.post(ROOT + "/github", headers=KEY, json=data)
    assert result.status_code == 403 and not calls


async def test_malformed_stage_is_retryable(db, client, tmp_path, monkeypatch):
    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(scanner, "scan", safe)
    row = (await client.post(ROOT + "/text", headers=KEY, json=TEXT)).json()
    root = next(tmp_path.rglob("SKILL.md")).parent
    (root / "invalid-link").symlink_to(root / "SKILL.md")
    await run_job()
    assert (await client.get(ROOT + "/" + row["id"])).json()["state"] == "retry_required"


async def test_lost_installed_file_is_held(db, client, tmp_path, monkeypatch):
    skill = await install(db, client, tmp_path, monkeypatch)
    (tmp_path / skill.storage_path).unlink()
    res = await client.post(
        f"/api/skills/{skill.id}/inspection/rescan", headers={"Idempotency-Key": "lost"}
    )
    assert res.status_code == 409


async def test_skill_sandbox_declaration_disables_host(tmp_path, monkeypatch):
    from app.agent_runtime import skill_executor
    from app.config import settings
    from tests.test_skill_executor_sandbox_denials import _ctx

    ctx = _ctx(tmp_path, slug="isolated", execution_profile={"requires_sandbox": True})
    monkeypatch.setattr(settings, "skill_sandbox_enabled", False)

    async def host(*args, **kwargs):
        pytest.fail("host fallback")

    monkeypatch.setattr(skill_executor, "_run_on_host", host)
    result = await skill_executor._create_skill_execute_tool(ctx).ainvoke(
        {
            "skill_directory": "/runtime/thread-sandbox/skills/isolated/",
            "command": "python scripts/run.py",
        }
    )
    assert "sandbox" in result


@pytest.mark.parametrize(
    "extra",
    [
        {"id": " "},
        {"metadata": []},
        {"expected_skill": None, "acceptable_skills": ["other"]},
        {"expected_skill": "target", "acceptable_skills": ["one", "one"]},
        {"expected_skill": "target", "acceptable_skills": [" other "]},
        {"expected": False, "ground_truth": 0},
        {"input": []},
        {"input": " "},
    ],
)
def test_invalid_eval_case_is_rejected_before_quote(extra):
    from app.skills.intake.evaluation import validate_cases

    with pytest.raises(ValueError, match="invalid|conflicting"):
        validate_cases([{"input": "question", **extra}], slug="target")


def test_import_retains_nested_criteria_and_materials():
    from app.schemas.skill_builder import JsonValue
    from app.services.skill_evaluation_file_adapter import normalize_evaluation_file_payload

    checks: list[JsonValue] = [{"type": "output_contains", "text": "answer"}]
    original: list[JsonValue] = [
        {"input": "question", "files": ["report.md"], "metadata": {"expected_skill": None}},
        {
            "question": "second",
            "ground_truth": "answer",
            "metadata": {"checks": checks},
        },
    ]
    rows = normalize_evaluation_file_payload({"evals": original})["evals"]
    assert isinstance(rows, list) and len(rows) == 2
    first, second = rows
    assert isinstance(first, dict) and isinstance(second, dict)
    materials, criteria = first["metadata"], second["metadata"]
    assert isinstance(materials, dict) and isinstance(criteria, dict)
    assert materials["files"] == ["report.md"]
    assert criteria["checks"] == [{"type": "output_contains", "text": "answer"}]
    assert criteria["source_schema"] == "skill_evaluator"


def test_duplicate_normalized_case_identifiers():
    from app.skills.intake.evaluation import validate_cases

    with pytest.raises(ValueError, match="invalid|conflicting"):
        validate_cases([{"input": "a", "metadata": {"id": 1}}, {"input": "b", "id": "1"}])


def test_repeated_grade_fields_are_not_a_success():
    import json

    from app.skills.intake.evaluation import CRITERIA, grade

    raw = json.dumps({"criteria": dict.fromkeys(CRITERIA, True), "goal_met": 0})
    with pytest.raises(ValueError, match="invalid|conflicting"):
        grade(raw[:-1] + ',"goal_met":1}')


async def test_eval_save_checks_alternatives_before_quoting(db, client, tmp_path, monkeypatch):
    skill = await install(db, client, tmp_path, monkeypatch)
    response = await client.post(
        f"/api/skills/{skill.id}/evaluations",
        json={
            "name": "selection",
            "evals": [
                {
                    "input": "test",
                    "expected_skill": skill.slug,
                    "acceptable_skills": ["not-installed"],
                }
            ],
        },
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("expected", "grade"), [(0, True), (False, True), ("  ", False), ({}, False)]
)
def test_goal_is_not_truthiness(expected, grade):
    from app.skills.intake.paid import has_goal

    assert has_goal({"expected": expected}) is grade


async def test_live_file_removed_after_enqueue_expires_inspection(
    db, client, tmp_path, monkeypatch
):
    skill = await install(db, client, tmp_path, monkeypatch)
    path = f"/api/skills/{skill.id}"
    result = await client.post(path + "/inspection/rescan", headers={"Idempotency-Key": "race"})
    assert result.status_code == 202
    (tmp_path / skill.storage_path).unlink()
    await run_job()
    status = (await client.get(ROOT + "/" + result.json()["id"])).json()
    assert status["state"] == "expired"
    assert (await client.get(path + "/content")).status_code == 409
