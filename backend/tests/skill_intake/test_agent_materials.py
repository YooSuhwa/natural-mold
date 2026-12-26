import hashlib
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.config import settings
from app.exceptions import AppError
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationRun, SkillEvaluationSet
from app.models.skill_intake import SkillIntake
from app.services.skill_evaluation_access import (
    AuthorizedEvaluationSkill,
    SkillEvaluationAccessPlanner,
)
from app.skills.intake import scanner
from app.skills.intake.agent_materials import (
    cleanup_workspace,
    inspect_materials,
    prepare_materials,
)
from app.skills.package_hash import compute_package_tree_hash, digest_package_files
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.skill_intake.test_manifest import package
from tests.skill_intake.test_workflow import KEY, ROOT, run_job, safe, setup

SECRET = "EXPECTED-ONLY-ON-GRADER"
SCRIPT = "scripts/sum.py"
INPUT = "inputs/sales.csv"
BUNDLE = {
    SCRIPT: b'print("hello")',
    "scripts/report.cjs": b"console.log(1)",
    "guide.md": b"See the guide",
    INPUT: b"sales\n10\n20",
    "inputs/other.txt": (SECRET + "-other").encode(),
    "inputs/from-archive.txt": (SECRET + "-old").encode(),
    "inputs/unselected.csv": (SECRET + "-hidden").encode(),
    "evals/evals.json": json.dumps(
        {"evals": [{"input": "new", "expected": SECRET, "files": ["inputs/other.txt"]}]}
    ),
    "evals/answers.txt": SECRET,
}


async def install(db, client, monkeypatch, tmp_path, entries):
    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    monkeypatch.setattr(scanner, "scan", safe)
    result = await client.post(
        "/api/skills/upload", files={"file": ("sales.zip", package(**entries))}
    )
    assert result.status_code == 409, result.text
    url = ROOT + "/" + result.json()["error"]["details"]["intake_id"]
    await run_job()
    view = (await client.get(url)).json()
    assert view["state"] == "ready", view
    proof = {k: view[k] for k in ("report_digest", "decision_digest")}
    result = await client.post(url + "/commit", headers=KEY, json=proof)
    assert result.status_code == 201, result.text
    skill = await db.get(Skill, UUID(result.json()["skill_id"]))
    cases = SkillEvaluationSet(
        user_id=TEST_USER_ID,
        skill_id=skill.id,
        name="Current",
        source_kind="manual",
        evals=[
            {"input": "해당 내용을 더해 줘", "metadata": {"files": [INPUT]}},
            {"input": "별개 요청", "files": ["inputs/unselected.csv"]},
        ],
    )
    db.add(cases)
    await db.commit()
    return unit_context(TEST_USER_ID), skill, cases


@pytest.fixture
async def installed(db, client, monkeypatch, tmp_path):
    return await install(db, client, monkeypatch, tmp_path, BUNDLE)


async def test_original_is_not_replaced_by_the_sanitized_copy(db, installed, tmp_path, caplog):
    ctx, skill, cases = installed
    db.add(
        SkillEvaluationSet(
            skill_id=skill.id,
            user_id=ctx.user_id,
            name="Archived",
            source_kind="builder",
            generation_strategy={"hidden": True},
            evals=[{"input": "old", "files": ["inputs/from-archive.txt"]}],
        )
    )
    await db.commit()
    run = SkillEvaluationRun(
        id=uuid4(),
        kind="agent",
        skill_id=skill.id,
        user_id=ctx.user_id,
        run_config={"quote": {"kind": "agent"}},
    )
    runtime = await SkillEvaluationAccessPlanner().runtime_context(
        db, run, AuthorizedEvaluationSkill(skill, ctx)
    )
    assert not (tmp_path / "runtime" / str(run.id)).exists()
    proof = await prepare_materials(
        db, ctx, skill, cases, case_indexes=[0], runtime_context=runtime
    )
    assert proof.scripts == await inspect_materials(db, ctx, skill)
    assert set(proof.scripts) == {SCRIPT, "scripts/report.cjs"}
    tree = tmp_path / skill.storage_path
    pins = proof.plan()
    assert pins["source_hash"] == compute_package_tree_hash(tree)
    assert pins["source_hash"] != pins["skill_hash"]
    assert pins["input_hashes"] == {"0": digest_package_files([(INPUT, BUNDLE[INPUT])])}
    assert SECRET not in json.dumps(pins)
    with_skill = proof.open_trial(run_id=run.id, trial_id=uuid4(), case_index=0, has_skill=True)
    without = proof.open_trial(run_id=run.id, trial_id=uuid4(), case_index=0, has_skill=False)
    try:
        assert with_skill.inputs == without.inputs == {INPUT: BUNDLE[INPUT]}
        assert not without.skill and not without.scripts
        assert not (
            tmp_path / "skill-evaluation-runs" / str(run.id) / str(without.trial_id) / "skills"
        ).exists()
        assert INPUT not in with_skill.skill
        assert "guide.md" in with_skill.skill
        assert digest_package_files(sorted(with_skill.skill.items())) == pins["skill_hash"]
        with_skill.skill[SCRIPT] = b"changed"
        assert with_skill.skill[SCRIPT] == BUNDLE[SCRIPT]
        with_skill.inputs.clear()
        assert with_skill.inputs == without.inputs
        for workspace in (with_skill, without):
            assert SECRET not in repr(workspace)
            assert all(SECRET.encode() not in body for body in workspace.skill.values())
            for name, args in (
                ("ls", {}),
                ("glob", {"pattern": "**/*"}),
                ("grep", {"pattern": SECRET}),
                ("read_file", {"file_path": "/skills/demo/evals/evals.json"}),
                ("read_file", {"file_path": "/inputs/inputs/unselected.csv"}),
            ):
                content, access = workspace.invoke(name, args)
                assert SECRET not in content and SECRET not in json.dumps(access)
                assert str(tmp_path) not in content and str(tmp_path) not in json.dumps(access)
            assert workspace.invoke("grep", {"pattern": SECRET})[1]["items"] == []
        assert SECRET not in caplog.text
        assert not without.invoke("glob", {"pattern": "*", "path": "/skills"})[1]["items"]
        assert (
            without.invoke("read_file", {"file_path": "/skills/demo/SKILL.md"})[1]["outcome"]
            == "denied"
        )
        assert (
            with_skill.invoke("write_file", {"file_path": "/outputs/one", "content": "1"})[1][
                "outcome"
            ]
            == "ok"
        )
        assert not without.outputs
        assert (tree / "evals/evals.json").read_text() == BUNDLE["evals/evals.json"]
    finally:
        with_skill.close()
        without.verify()
        without.close()
    cleanup_workspace(run.id, without.trial_id)
    assert not (tmp_path / "skill-evaluation-runs" / str(run.id)).exists()
    assert compute_package_tree_hash(tree) == pins["source_hash"]


async def test_bad_inputs_are_rejected_before_a_quote(db, client, tmp_path, monkeypatch):
    entries = {
        **BUNDLE,
        "other.py": "pass",
        "notes": "#!/bin/bash\ntrue",
        "binary": b"x\x00",
        "not-utf8": b"\xff",
        "hidden/.private.txt": "hidden",
        "oversized": bytes(16385).replace(b"\x00", b"x"),
        "one-byte": "x",
        **{f"part-{i}": "x" * 16384 for i in range(5)},
    }
    ctx, skill, cases = await install(db, client, monkeypatch, tmp_path, entries)
    for files in (
        ["evals/evals.json"],
        ["evals/answers.txt"],
        ["SKILL.md"],
        [SCRIPT],
        ["other.py"],
        ["notes"],
        ["hidden/.private.txt"],
        ["binary"],
        ["not-utf8"],
        ["oversized"],
        ["missing"],
        [INPUT, INPUT],
        [f"part-{i}" for i in range(5)],
        [*[f"part-{i}" for i in range(4)], "one-byte"],
    ):
        cases.evals = [{"input": "test", "files": [*files]}]
        with pytest.raises(AppError) as exc:
            await prepare_materials(db, ctx, skill, cases, case_indexes=[0])
        assert exc.value.code == "invalid_material", files
    cases.evals = [{"input": "test", "files": [f"part-{i}" for i in range(4)]}]
    assert (await prepare_materials(db, ctx, skill, cases, case_indexes=[0])).scripts


@pytest.mark.parametrize("source", ["embedded", "archived"])
async def test_evaluation_inputs_cannot_be_reassigned_to_an_unrelated_case(db, installed, source):
    ctx, skill, cases = installed
    if source == "embedded":
        origin = {"input": "new", "files": ["inputs/other.txt"]}
    else:
        origin = {"input": "old", "files": ["inputs/from-archive.txt"]}
        db.add(
            SkillEvaluationSet(
                skill_id=skill.id,
                user_id=ctx.user_id,
                name="Archived",
                source_kind="builder",
                generation_strategy={"hidden": True},
                evals=[origin],
            )
        )
        await db.commit()
    cases.evals = [{**origin, "expected": "채점 기준 수정"}]
    assert (await prepare_materials(db, ctx, skill, cases, case_indexes=[0])).scripts
    cases.evals = [{**origin, "input": "무관한 자료를 정리해 줘"}]
    with pytest.raises(AppError) as exc:
        await prepare_materials(db, ctx, skill, cases, case_indexes=[0])
    assert exc.value.code == "invalid_material"


async def test_shared_input_is_present_once_in_each_selected_arm(db, installed):
    ctx, skill, cases = installed
    cases.evals = [
        {"input": "합계", "files": [INPUT]},
        {"input": {"operation": "평균"}, "metadata": {"files": [INPUT]}},
        {"input": "다른 자료", "files": ["inputs/unselected.csv"]},
    ]
    materials = await prepare_materials(db, ctx, skill, cases, case_indexes=[0, 1])
    run_id = uuid4()
    for index in (0, 1):
        for available in (True, False):
            workspace = materials.open_trial(
                run_id=run_id, trial_id=uuid4(), case_index=index, has_skill=available
            )
            try:
                assert workspace.inputs == {INPUT: BUNDLE[INPUT]}
                assert INPUT not in workspace.skill
                assert "inputs/unselected.csv" not in workspace.skill
                workspace.verify()
            finally:
                workspace.close()


@pytest.mark.parametrize(
    "slug", ["xlsx-studio", "hwpx-studio", "pptx-studio", "verified-document", "image-generation"]
)
def test_exclusive_skill_environments_are_not_general_script_runners(slug):
    from app.skills.intake.agent_materials import _eligibility

    with pytest.raises(AppError) as exc:
        _eligibility(Skill(slug=slug), {})
    assert exc.value.code == "unsupported_skill"


@pytest.mark.parametrize(
    "manifest",
    [
        "{",
        '{"evals":[{"input":"a","expected":NaN}]}',
        '{"evals":[]}',
        '{"evals":[{"input":"a","files":"not-a-list"}]}',
        '{"evals":[{"input":"a","files":[],"files":["hidden.txt"]}]}',
    ],
)
async def test_unknown_material_source_is_held(db, client, tmp_path, monkeypatch, manifest):
    ctx, skill, cases = await install(
        db, client, monkeypatch, tmp_path, {**BUNDLE, "evals/evals.json": manifest}
    )
    with pytest.raises(AppError) as exc:
        await prepare_materials(db, ctx, skill, cases, case_indexes=[0])
    assert exc.value.code == "invalid_material"


async def test_valid_proof_cannot_substitute_for_an_understood_source(db, installed, monkeypatch):
    from app.skills.intake import evidence

    ctx, skill, cases = installed
    proof = await evidence.verify(db, ctx, skill, required=True)
    assert proof is not None
    intake = await db.get(SkillIntake, proof.intake_id)
    assert intake is not None
    intake.source_ref = {**intake.source_ref, "origin": "unrecognized"}
    await db.commit()

    async def original_proof(*args, **kwargs):
        return proof

    monkeypatch.setattr(evidence, "verify", original_proof)
    with pytest.raises(AppError) as exc:
        await prepare_materials(db, ctx, skill, cases, case_indexes=[0])
    assert exc.value.code == "invalid_material"


async def test_source_reference_and_installation_are_rechecked(db, installed, tmp_path):
    ctx, skill, cases = installed
    assert await inspect_materials(db, ctx, skill)
    intake = await db.scalar(select(SkillIntake).filter_by(user_id=ctx.user_id, state="committed"))
    original = intake.source_ref
    intake.source_ref = {**original, "count": -1}
    await db.commit()
    with pytest.raises(AppError) as exc:
        await prepare_materials(db, ctx, skill, cases, case_indexes=[0])
    assert exc.value.code == "skill_held"
    intake.source_ref = original
    await db.commit()
    (tmp_path / skill.storage_path / SCRIPT).write_text("pass")
    with pytest.raises(AppError) as exc:
        await prepare_materials(db, ctx, skill, cases, case_indexes=[0])
    assert exc.value.code == "skill_held"


async def test_output_replacement_is_whole_and_repeatable(db, installed, monkeypatch):
    materials = await prepare_materials(db, *installed, case_indexes=[0])
    workspace = materials.open_trial(run_id=uuid4(), trial_id=uuid4(), case_index=0, has_skill=True)
    try:
        binary = b"\xff\xfe"
        workspace.replace_outputs({"sub/dir/foo.bin": binary})
        assert workspace.files() == [
            {
                "name": "sub/dir/foo.bin",
                "size_bytes": 2,
                "sha256": hashlib.sha256(binary).hexdigest(),
            }
        ]
        assert (
            workspace.invoke("read_file", {"file_path": "/outputs/sub/dir/foo.bin"})[1]["outcome"]
            == "error"
        )
        bad_files = [
            {"../bad.txt": b"x"},
            {"a/b/c/d/f": b"x"},
            {"x": b"1", "X": b"2"},
            {"é": b"1", "e\u0301": b"2"},
            {"a": b"1", "a/b": b"2"},
            {"file": bytes(1024**2 + 1)},
            {str(i): b"" for i in range(17)},
            {str(i): bytes(1024**2) for i in range(5)},
        ]
        for invalid in bad_files:
            with pytest.raises(AppError) as exc:
                workspace.replace_outputs(invalid)
            assert exc.value.code == "sandbox_error"
            assert workspace.outputs == {"sub/dir/foo.bin": binary}
        monkeypatch.setattr(settings, "artifact_max_bytes", 4)
        with pytest.raises(AppError) as exc:
            workspace.replace_outputs({"new": b"12345"})
        assert exc.value.code == "sandbox_error"
        workspace.replace_outputs({"one": b"a"})
        assert "sub/dir/foo.bin" not in workspace.outputs
        assert workspace.outputs["one"] == b"a"
    finally:
        workspace.close()


@pytest.mark.parametrize(
    ("entries", "reason"),
    [
        ({"scripts/readme.txt": "no scripts"}, "no_script"),
        ({"bin/run.py": "print(1)"}, "no_script"),
        (
            {
                SCRIPT: "print(1)",
                "agents/moldy.yaml": "execution_profile: {requires_network: true}",
            },
            "network_required",
        ),
        (
            {SCRIPT: "print(1)", "agents/moldy.yaml": "tool_dependencies: [research_search]"},
            "network_required",
        ),
        (
            {
                SCRIPT: "print(1)",
                "agents/moldy.yaml": "execution_profile: {requires_workspace: true}",
            },
            "unsupported_skill",
        ),
        (
            {
                SCRIPT: "print(1)",
                "agents/moldy.yaml": (
                    "credential_requirements:\n"
                    "  - key: api\n"
                    "    definition_key: http_bearer\n"
                    "    required: true\n"
                    "    label: API\n"
                    "    fields: [token]\n"
                ),
            },
            "credential_required",
        ),
    ],
)
async def test_declared_execution_requirements_apply_to_inspection_and_planning(
    db, client, tmp_path, monkeypatch, entries, reason
):
    ctx, skill, cases = await install(db, client, monkeypatch, tmp_path, {**entries, INPUT: b"1"})
    with pytest.raises(AppError) as exc:
        await inspect_materials(db, ctx, skill)
    assert exc.value.code == reason
    with pytest.raises(AppError) as exc:
        await prepare_materials(db, ctx, skill, cases, case_indexes=[0])
    assert exc.value.code == reason
    assert not (tmp_path / "skill-evaluation-runs").exists()


async def test_case_inputs_are_separate_and_stable_across_order_and_repeats(
    db, installed, tmp_path
):
    first = await prepare_materials(db, *installed, case_indexes=[1, 0])
    second = await prepare_materials(db, *installed, case_indexes=[0, 1])
    assert first.plan() == second.plan()
    run_id = uuid4()
    one = first.open_trial(run_id=run_id, trial_id=uuid4(), case_index=1, has_skill=True)
    other = second.open_trial(run_id=run_id, trial_id=uuid4(), case_index=0, has_skill=True)
    repeat = first.open_trial(run_id=run_id, trial_id=uuid4(), case_index=0, has_skill=True)
    try:
        assert one.inputs == {"inputs/unselected.csv": BUNDLE["inputs/unselected.csv"]}
        assert other.inputs == repeat.inputs == {INPUT: BUNDLE[INPUT]}
        assert not set(one.inputs).intersection(other.skill)
        assert not set(other.inputs).intersection(one.skill)
        other.replace_outputs({"one.txt": b"unshared"})
        assert not one.outputs and not repeat.outputs
        assert repeat.invoke("grep", {"pattern": "unshared"})[1]["items"] == []
    finally:
        repeat.close()
        one.close()
        other.close()
    assert not (tmp_path / "skill-evaluation-runs" / str(run_id)).exists()
    with pytest.raises(AppError) as exc:
        first.open_trial(run_id=run_id, trial_id=uuid4(), case_index=2, has_skill=True)
    assert exc.value.code == "invalid_material"


async def test_unrelated_sets_or_runtime_cannot_supply_inputs(db, installed, tmp_path):
    ctx, skill, cases = installed
    current = SkillEvaluationAccessPlanner()
    run = SkillEvaluationRun(id=uuid4(), skill_id=skill.id, user_id=ctx.user_id, kind="agent")
    runtime = await current.runtime_context(db, run, AuthorizedEvaluationSkill(skill, ctx))
    runtime.descriptors[skill.slug].runtime_storage_path = tmp_path
    with pytest.raises(AppError) as exc:
        await prepare_materials(db, ctx, skill, cases, case_indexes=[0], runtime_context=runtime)
    assert exc.value.code == "skill_held"
    mismatched = SkillEvaluationSet(skill_id=uuid4(), user_id=ctx.user_id, evals=cases.evals)
    with pytest.raises(AppError) as exc:
        await prepare_materials(db, ctx, skill, mismatched, case_indexes=[0])
    assert exc.value.code == "skill_held"
    with pytest.raises(AppError) as exc:
        await prepare_materials(db, unit_context(uuid4()), skill, cases, case_indexes=[0])
    assert exc.value.code == "skill_held"


async def test_only_the_approved_revision_of_the_selected_skill_can_be_mounted(db, installed):
    from app.services.skill_evaluation_worker_types import SkillEvaluationExecutionError

    ctx, skill, cases = installed
    target = AuthorizedEvaluationSkill(skill, ctx)
    planner = SkillEvaluationAccessPlanner()
    run = SkillEvaluationRun(id=uuid4(), user_id=ctx.user_id, skill_id=uuid4(), kind="agent")
    with pytest.raises(SkillEvaluationExecutionError, match="skill_held"):
        await planner.runtime_context(db, run, target)
    run.skill_id = skill.id
    runtime = await planner.runtime_context(db, run, target)
    runtime.descriptors[skill.slug].revision_id = uuid4()
    with pytest.raises(AppError) as exc:
        await prepare_materials(db, ctx, skill, cases, case_indexes=[0], runtime_context=runtime)
    assert exc.value.code == "skill_held"
