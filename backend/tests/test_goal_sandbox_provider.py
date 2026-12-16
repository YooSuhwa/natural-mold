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

    from app.agent_runtime.personal_sandbox_files import preserve_outputs

    sandbox = AsyncMock()
    run_id = uuid4()
    original = tmp_path / "report.docx"
    original.write_bytes(b"first")
    files = {"report.docx": b"second"}
    stdout = await preserve_outputs(
        sandbox,
        tmp_path,
        files,
        json.dumps({"ok": True, "file": "report.docx", "path": "/workspace/outputs/report.docx"}),
        run_id,
    )
    name = f"report-{run_id.hex[:12]}.docx"
    assert json.loads(stdout)["file"] == name
    moved = sandbox.files.move_files.await_args.args[0][0]
    assert moved.src == "/workspace/.moldy-export/report.docx"
    assert moved.dest == f"/workspace/.moldy-export/{name}"
    provider.publish_outputs(tmp_path, files)
    assert original.read_bytes() == b"first"
    assert (tmp_path / name).read_bytes() == b"second"


async def test_personal_inputs_keep_existing_files_and_select_only_explicit_work_files(
    tmp_path: Path,
) -> None:
    from app.agent_runtime.personal_sandbox_files import inputs_for_call, stage_inputs

    work = tmp_path / ".moldy-work"
    work.mkdir()
    (tmp_path / "sample.txt").write_bytes(b"public")
    (work / "selected.csv").write_bytes(b"chosen")
    (work / "other.csv").write_bytes(b"other")
    (work / "link.csv").symlink_to(work / "selected.csv")
    args = ["python", "scripts/count.py", "--data=/workspace/outputs/.moldy-work/selected.csv"]
    inputs = inputs_for_call(tmp_path, args)
    assert inputs == {"sample.txt": b"public", ".moldy-work/selected.csv": b"chosen"}
    with pytest.raises(SkillSandboxError):
        inputs_for_call(tmp_path, [*args, "/workspace/outputs/.moldy-work/link.csv"])
    sandbox = AsyncMock()
    sandbox.commands.run.return_value = _result("")
    await stage_inputs(sandbox, inputs)
    entries = sandbox.files.write_files.await_args.args[0]
    assert {entry.path for entry in entries} == {f"/workspace/outputs/{name}" for name in inputs}
    assert all(entry.owner == "root" and entry.mode == 600 for entry in entries)
    sandbox.commands.run.assert_awaited_once_with("chown -R 1000:1000 /workspace/outputs")


async def test_public_input_round_trip_only_publishes_new_or_changed_files(tmp_path: Path) -> None:
    import hashlib
    import json
    from uuid import uuid4

    from app.agent_runtime.personal_sandbox_files import preserve_outputs

    sandbox = AsyncMock()
    inputs = {"a.txt": b"a", "b.txt": b"b", "same.txt": b"same"}
    for name, content in inputs.items():
        (tmp_path / name).write_bytes(content)
    after = {"a.txt": b"A", "b.txt": b"B", "same.txt": b"same", "new.txt": b"new"}
    manifest = {key: [len(val), hashlib.sha256(val).hexdigest()] for key, val in after.items()}
    sandbox.commands.run.return_value = _result(json.dumps(manifest))
    sandbox.files.read_bytes.side_effect = lambda path: after[Path(path).name]
    outputs = await provider.collect_outputs(sandbox, inputs=inputs)
    assert outputs == {"a.txt": b"A", "b.txt": b"B", "new.txt": b"new"}
    assert sandbox.files.read_bytes.await_count == 3
    run_id = uuid4()
    suffix = run_id.hex[:12]
    (tmp_path / f"a-{suffix}.txt").write_bytes(b"keep")
    stdout = "parsed three records"
    assert await preserve_outputs(sandbox, tmp_path, outputs, stdout, run_id) == stdout
    assert outputs == {f"a-{suffix}-2.txt": b"A", f"b-{suffix}.txt": b"B", "new.txt": b"new"}
    provider.publish_outputs(tmp_path, outputs)
    for name, content in inputs.items():
        assert (tmp_path / name).read_bytes() == content
    assert (tmp_path / f"a-{suffix}.txt").read_bytes() == b"keep"


def _local_commands(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    monkeypatch.setattr(type(provider.settings), "personal_docker", property(lambda _: True))
    commands = AsyncMock()
    commands.run.return_value = SimpleNamespace(id="job", error=None)
    commands.get_command_status.return_value = SimpleNamespace(
        id="job", running=False, exit_code=0, error=None
    )
    commands.get_background_command_logs.return_value = SimpleNamespace(
        content="cached\n", cursor=7
    )
    return commands


async def test_local_helper_waits_for_exit_before_reading_logs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands = _local_commands(monkeypatch)
    commands.get_command_status.side_effect = [
        SimpleNamespace(id="job", running=True, exit_code=None),
        commands.get_command_status.return_value,
    ]
    sandbox = AsyncMock(commands=commands)
    await provider.prepare_workspace(sandbox, [], new=False, skill_hash="b" * 64)
    commands.run.assert_awaited_once()
    opts = commands.run.await_args.kwargs["opts"]
    assert opts.background and opts.timeout.total_seconds() > 0
    assert [call[0] for call in commands.mock_calls] == [
        "run",
        "get_command_status",
        "get_command_status",
        "get_background_command_logs",
    ]
    commands.get_background_command_logs.assert_awaited_once_with("job")
    sandbox.files.write_files.assert_not_awaited()


@pytest.mark.parametrize(
    "case",
    ["missing", "start_error", "mismatch", "unknown", "failed", "killed", "partial", "timeout"],
)
async def test_local_helper_never_replays_or_accepts_uncertain_results(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    commands = _local_commands(monkeypatch)
    started = commands.run.return_value
    status = commands.get_command_status.return_value
    if case == "missing":
        started.id = None
    elif case == "start_error":
        started.error = "unavailable"
    elif case == "mismatch":
        status.id = "other"
    elif case == "unknown":
        status.running = None
    elif case == "failed":
        status.exit_code = 1
    elif case == "killed":
        status.exit_code = -1
    elif case == "partial":
        commands.get_background_command_logs.return_value.cursor = 99
    else:
        commands.get_command_status.side_effect = TimeoutError
    sandbox = AsyncMock(commands=commands)
    with pytest.raises(SkillSandboxError):
        await provider.prepare_workspace(sandbox, [], new=False, skill_hash="b" * 64)
    commands.run.assert_awaited_once()
    if case != "partial":
        commands.get_background_command_logs.assert_not_awaited()
    sandbox.files.write_files.assert_not_awaited()


async def test_cancelled_local_helper_does_not_fetch_logs_or_relaunch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    commands = _local_commands(monkeypatch)
    commands.get_command_status.side_effect = asyncio.CancelledError
    sandbox = AsyncMock(commands=commands)
    with pytest.raises(asyncio.CancelledError):
        await provider.prepare_workspace(sandbox, [], new=False, skill_hash="b" * 64)
    commands.run.assert_awaited_once()
    commands.get_command_status.assert_awaited_once_with("job")
    commands.get_background_command_logs.assert_not_awaited()
    sandbox.files.write_files.assert_not_awaited()
