"""Remote command budget and fail-closed boundaries for a retained workspace."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agent_runtime import goal_sandbox_provider as provider
from app.agent_runtime.skill_sandbox import SkillSandboxError


def _result(text: str = "", code: int = 0) -> SimpleNamespace:
    return SimpleNamespace(
        exit_code=code, logs=SimpleNamespace(stdout=[SimpleNamespace(text=text)])
    )


@pytest.mark.parametrize("new", [True, False])
async def test_uncached_tree_is_read_only_before_atomic_install(new: bool) -> None:
    sandbox = AsyncMock()
    sandbox.commands.run.return_value = _result("upload")
    digest = "a" * 64
    package = f"/workspace/.moldy-skills/{digest}"
    staging = f"{package}.upload"
    await provider.prepare_workspace(
        sandbox, [("scripts/stage.py", b"pass")], new=new, skill_hash=digest
    )
    sandbox.commands.run.assert_awaited_once()
    command = sandbox.commands.run.await_args.args[0]
    assert command.index("/proc") < command.index(f"mkdir -m 0700 {staging}")
    assert f"ln -sfnT {package} /workspace/skill" in command
    assert "find /workspace/outputs -mindepth 1 -delete" in command
    files = sandbox.files
    assert [call[0] for call in files.mock_calls] == [
        "write_files",
        "set_permissions",
        "move_files",
        "write_file",
    ]
    (entry,) = files.write_files.await_args.args[0]
    assert entry.path == f"{staging}/scripts/stage.py"
    dirs = files.set_permissions.await_args.args[0]
    assert {d.path for d in dirs} == {staging, f"{staging}/scripts"}
    for item in [entry, *dirs]:
        assert (item.owner, item.group, item.mode) == ("root", "root", 555)
    (move,) = files.move_files.await_args.args[0]
    assert (move.src, move.dest) == (staging, package)
    files.write_file.assert_awaited_once_with(
        f"{package}.ready", b"ready", mode=444, owner="root", group="root"
    )


@pytest.mark.parametrize("operation", ["write_files", "set_permissions", "move_files"])
async def test_partial_install_is_never_marked_ready(operation: str) -> None:
    sandbox = AsyncMock()
    sandbox.commands.run.return_value = _result("upload")
    getattr(sandbox.files, operation).side_effect = OSError("interrupted")
    with pytest.raises(OSError, match="interrupted"):
        await provider.prepare_workspace(sandbox, [("a", b"x")], new=True, skill_hash="a" * 64)
    sandbox.files.write_file.assert_not_awaited()
    if operation != "move_files":
        sandbox.files.move_files.assert_not_awaited()


@pytest.mark.parametrize("name", ["../other", "/outside", "./", "a/../../other"])
async def test_package_entries_stay_inside_staging(name: str) -> None:
    sandbox = AsyncMock()
    sandbox.commands.run.return_value = _result("upload")
    with pytest.raises(SkillSandboxError):
        await provider.prepare_workspace(sandbox, [(name, b"x")], new=True, skill_hash="a" * 64)
    sandbox.files.write_files.assert_not_awaited()


async def test_cached_package_checks_processes_and_switches_without_upload() -> None:
    sandbox = AsyncMock()
    sandbox.commands.run.return_value = _result("cached")
    await provider.prepare_workspace(sandbox, [], new=False, skill_hash="b" * 64)
    sandbox.files.write_files.assert_not_awaited()
    sandbox.commands.run.assert_awaited_once()
    command = sandbox.commands.run.await_args.args[0]
    assert command.index("/proc") < command.index("ln -sfnT")
    assert "find /workspace/outputs -mindepth 1 -delete" in command


@pytest.mark.parametrize("response", [_result("upload", 1), _result("unexpected"), _result("")])
async def test_uncertain_setup_does_not_write_package(response: SimpleNamespace) -> None:
    sandbox = AsyncMock()
    sandbox.commands.run.return_value = response
    with pytest.raises(SkillSandboxError):
        await provider.prepare_workspace(sandbox, [], new=True, skill_hash="c" * 64)
    sandbox.files.write_files.assert_not_awaited()


async def test_snapshot_checks_processes_before_reading_in_one_command() -> None:
    sandbox = AsyncMock()
    sandbox.commands.run.return_value = _result("{}")
    assert await provider.collect_outputs(sandbox) == {}
    sandbox.commands.run.assert_awaited_once()
    command = sandbox.commands.run.await_args.args[0]
    assert command.index("/proc") < command.index("os.scandir")
    sandbox.commands.run.return_value = _result("{}", 1)
    with pytest.raises(SkillSandboxError):
        await provider.collect_outputs(sandbox)
    sandbox.files.read_bytes.assert_not_awaited()


async def test_personal_document_collision_keeps_the_original_and_renames_the_receipt(
    tmp_path: Path,
) -> None:
    import json
    from uuid import uuid4

    from app.agent_runtime.personal_sandbox_document import preserve_document

    sandbox = AsyncMock()
    run_id = uuid4()
    original = tmp_path / "report.docx"
    original.write_bytes(b"first")
    files = {"report.docx": b"second"}
    stdout = await preserve_document(sandbox, tmp_path, files, "ok", run_id)
    name = f"report-{run_id.hex[:12]}.docx"
    assert json.loads(stdout)["file"] == name
    moved = sandbox.files.move_files.await_args.args[0][0]
    assert moved.src == "/workspace/.moldy-export/report.docx"
    assert moved.dest == f"/workspace/.moldy-export/{name}"
    provider.publish_outputs(tmp_path, files)
    assert original.read_bytes() == b"first"
    assert (tmp_path / name).read_bytes() == b"second"
