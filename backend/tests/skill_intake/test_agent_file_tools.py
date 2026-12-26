import json
from uuid import uuid4

import pytest

from app.config import settings
from app.exceptions import AppError
from app.skills.intake.agent_materials import TrialWorkspace, cleanup_workspace

SCRIPT = "scripts/count.py"
INSTRUCTION = "/skills/count/SKILL.md"
INPUT = "/inputs/readme.txt"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    trial = TrialWorkspace.open(
        run_id=uuid4(),
        trial_id=uuid4(),
        slug="count",
        scripts=(SCRIPT,),
        skill=(("SKILL.md", "표에서 합계를 구합니다.".encode()), (SCRIPT, b"print(3)")),
        inputs=(("readme.txt", "가\n나\n다".encode()),),
    )
    yield trial
    trial.close()


def test_only_bodies_delivered_to_the_agent_count_as_usage(workspace):
    text, listed = workspace.invoke("ls", {"path": "/skills/count"})
    assert INSTRUCTION in text
    assert {"path": INSTRUCTION, "body_bytes": 0} in listed["items"]
    assert listed["root"] == "/skills/count"
    text, globbed = workspace.invoke("glob", {"pattern": "**/*.md"})
    assert text == INSTRUCTION
    assert globbed["items"] == [{"path": INSTRUCTION, "body_bytes": 0}]
    text, read = workspace.invoke("read_file", {"file_path": INSTRUCTION})
    assert text == "표에서 합계를 구합니다."
    assert read["root"] == INSTRUCTION
    assert read["items"] == [{"path": INSTRUCTION, "body_bytes": len(text.encode())}]
    text, matched = workspace.invoke("grep", {"pattern": "합계", "glob": "*.md"})
    assert "합계" in text and INSTRUCTION in text
    assert matched["items"] == read["items"]
    assert workspace.invoke("grep", {"pattern": "합계", "glob": "*.py"})[1]["items"] == []
    text, partial = workspace.invoke("read_file", {"file_path": INPUT, "offset": 1, "limit": 1})
    assert text == "나\n"
    assert partial["items"] == [{"path": INPUT, "body_bytes": len(text.encode())}]
    text, missing = workspace.invoke("read_file", {"file_path": "/inputs/unknown"})
    assert missing["outcome"] == "error" and not missing["items"]


def test_model_can_only_create_and_edit_its_own_outputs(workspace):
    path = "/outputs/sub/notes.md"
    write = {"file_path": path, "content": "합계: 0\n합계: 0"}
    assert workspace.invoke("write_file", write)[1]["outcome"] == "ok"
    assert workspace.invoke("write_file", {**write, "content": "new"})[1]["outcome"] == "error"
    edit = {"file_path": path, "old_string": "0", "new_string": "30"}
    assert workspace.invoke("edit_file", edit)[1]["outcome"] == "error"
    assert workspace.invoke("edit_file", {**edit, "replace_all": True})[1]["outcome"] == "ok"
    result = "합계: 30\n합계: 30"
    assert workspace.invoke("read_file", {"file_path": path})[0] == result
    assert workspace.outputs == {"sub/notes.md": result.encode()}
    for name, args in (("write_file", write), ("edit_file", edit)):
        for target in (INPUT, INSTRUCTION, "/skills", "/outputs", "/outputs/../inputs/test"):
            attempted = {**args, "file_path": target}
            with pytest.raises(PermissionError):
                workspace.validate(name, attempted)
            assert workspace.invoke(name, attempted)[1]["outcome"] == "denied"
    assert workspace.invoke("read_file", {"file_path": INPUT})[0] == "가\n나\n다"
    assert workspace.invoke("read_file", {"file_path": INSTRUCTION})[0] == "표에서 합계를 구합니다."


def test_fail_before_the_first_dispatch_on_invalid_arguments(workspace):
    with pytest.raises(ValueError, match="offset"):
        workspace.validate("read_file", {"file_path": INPUT, "offset": False})
    with pytest.raises(ValueError, match="content"):
        workspace.validate("write_file", {"file_path": "/outputs/a"})
    with pytest.raises(ValueError, match="extra"):
        workspace.validate("ls", {"extra": "no"})
    with pytest.raises(PermissionError):
        workspace.validate("task", {})
    with pytest.raises(PermissionError):
        workspace.validate("grep", {"pattern": "hello", "path": "/skills/unknown"})
    assert not workspace.outputs


@pytest.mark.parametrize("tool", ["read_file", "grep"])
def test_truncated_evidence_counts_visible_utf8_bytes_only(workspace, tool):
    path = "/outputs/report.txt"
    workspace.replace_outputs({"report.txt": ("끝" * 5000 + "omitted").encode()})
    args = {"file_path": path} if tool == "read_file" else {"pattern": "끝"}
    text, evidence = workspace.invoke(tool, args)
    assert len(text.encode()) <= 7680
    assert "일부만" in text and "omitted" not in text and "�" not in text
    assert evidence["items"] == [
        {"path": path, "body_bytes": len("끝".encode()) * text.count("끝")}
    ]


def test_file_schemas_describe_no_host_or_skill_specific_paths(workspace, tmp_path):
    schemas = {tool["function"]["name"]: tool["function"] for tool in workspace.tools()}
    assert schemas["write_file"]["parameters"]["additionalProperties"] is False
    assert "file_path" in schemas["read_file"]["parameters"]["required"]
    assert "execute_in_skill" not in schemas
    serialized = json.dumps(schemas)
    assert str(tmp_path) not in serialized
    assert INSTRUCTION not in serialized
    assert "print(3)" not in serialized


@pytest.mark.parametrize("replacement", ["changed", "link", "hardlink", "subdirectory"])
def test_files_must_still_match_the_verified_copy_before_use(workspace, tmp_path, replacement):
    root = tmp_path / "skill-evaluation-runs" / str(workspace.run_id) / str(workspace.trial_id)
    target = root / INPUT.removeprefix("/")
    target.unlink()
    alternate = tmp_path / "another.txt"
    alternate.write_text("가\n나\n다")
    if replacement == "changed":
        target.write_text("changed")
    elif replacement == "link":
        target.symlink_to(alternate)
    elif replacement == "hardlink":
        target.hardlink_to(alternate)
    else:
        target.parent.rmdir()
        target.parent.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(AppError) as exc:
        workspace.invoke("read_file", {"file_path": INPUT})
    assert exc.value.code == "evaluation_changed"
    workspace.close()
    assert not root.exists() and alternate.read_text() == "가\n나\n다"


def test_unverified_files_cannot_be_final_output_evidence(workspace, tmp_path):
    workspace.replace_outputs({"valid.txt": b"original"})
    root = tmp_path / "skill-evaluation-runs" / str(workspace.run_id) / str(workspace.trial_id)
    (root / "outputs" / "new.txt").symlink_to(root / "outputs" / "valid.txt")
    with pytest.raises(AppError) as exc:
        workspace.files()
    assert exc.value.code == "evaluation_changed"


def test_cleanup_retry_is_limited_to_the_owned_trial(workspace, tmp_path, monkeypatch):
    import shutil

    root = tmp_path / "skill-evaluation-runs" / str(workspace.run_id) / str(workspace.trial_id)
    with pytest.raises(AppError) as exc:
        TrialWorkspace.open(
            run_id=workspace.run_id,
            trial_id=workspace.trial_id,
            slug="other",
            inputs=(),
            skill=(),
            scripts=(),
        )
    assert exc.value.code == "sandbox_error"
    workspace.verify()
    cleanup_workspace(workspace.run_id, uuid4())
    assert root.exists()

    def unavailable(*args, **kwargs):
        raise OSError

    with monkeypatch.context() as failed:
        failed.setattr(shutil, "rmtree", unavailable)
        with pytest.raises(AppError) as exc:
            workspace.close()
        assert exc.value.code == "sandbox_error"
    assert root.exists()
    workspace.close()
    assert not root.exists() and not workspace.inputs and not workspace.skill
    with pytest.raises(AppError) as exc:
        workspace.verify()
    assert exc.value.code == "evaluation_changed"


def test_ambiguous_virtual_paths_cannot_reach_the_file_backend(workspace):
    for name, args in (
        ("ls", {"path": "//"}),
        ("glob", {"pattern": "../*"}),
        ("glob", {"pattern": "**/bad%2fname"}),
        ("read_file", {"file_path": "/inputs/readme.txt/"}),
        ("grep", {"pattern": "read", "path": "/inputs//"}),
        ("write_file", {"file_path": "/outputs/a%2fb", "content": "n"}),
    ):
        with pytest.raises(PermissionError):
            workspace.validate(name, args)
        assert workspace.invoke(name, args)[1]["outcome"] == "denied"
    assert not workspace.outputs


def test_failed_initial_copy_is_reclaimed_without_removing_another_trial(
    workspace, tmp_path, monkeypatch
):
    from app.skills.intake import agent_workspace

    def unavailable(*args, **kwargs):
        raise OSError

    other = uuid4()
    monkeypatch.setattr(agent_workspace, "_write", unavailable)
    with pytest.raises(AppError) as exc:
        TrialWorkspace.open(
            run_id=workspace.run_id,
            trial_id=other,
            slug="other",
            inputs=(),
            skill=(),
            scripts=(),
        )
    assert exc.value.code == "sandbox_error"
    assert not (tmp_path / "skill-evaluation-runs" / str(workspace.run_id) / str(other)).exists()
    workspace.verify()


def test_an_unconfirmed_removal_must_remain_retryable(workspace, monkeypatch):
    import shutil

    with monkeypatch.context() as failed:
        failed.setattr(shutil, "rmtree", lambda *args, **kwargs: None)
        with pytest.raises(AppError) as exc:
            workspace.close()
        assert exc.value.code == "sandbox_error"
        workspace.verify()
    workspace.close()
