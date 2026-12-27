import asyncio
import os
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from opensandbox import Sandbox
from opensandbox.models.filesystem import SearchEntry

from app.agent_runtime import evaluation_sandbox as runtime
from app.agent_runtime import skill_sandbox
from app.config import settings
from app.exceptions import AppError
from tests.evaluation_command_trial import CommandTrial

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_GOAL_SANDBOX_TEST") != "1", reason="needs an isolated OpenSandbox server"
)

_PYTHON = b"""
import os, pathlib, sys
assert os.getuid() == os.getgid() == 1000
assert not os.getgroups()
assert not set(os.environ).difference({
    'PATH', 'LANG', 'HOME', 'NODE_PATH', 'PYTHONDONTWRITEBYTECODE',
    'PYTHONPATH', 'INPUTS_DIR', 'OUTPUTS_DIR', 'SKILL_OUTPUT_DIR'
})
inputs = pathlib.Path(os.environ['INPUTS_DIR'])
outputs = pathlib.Path(os.environ['OUTPUTS_DIR'])
assert pathlib.Path.cwd() == pathlib.Path('/workspace/skill')
for root in [inputs, pathlib.Path.cwd()]:
    for p in (root, *root.rglob('*')):
        assert p.stat().st_uid == 0
        assert not os.access(p, os.W_OK)
assert not list(outputs.iterdir())
assert sys.argv[1] == "one argument"
folder = outputs / 'report' / 'day' / 'first'
folder.mkdir(parents=True)
(folder / 'data.bin').write_bytes(bytes([0,255]) + (inputs / 'sales' / 'day.csv').read_bytes())
print('completed')
print('synthetic error', file=sys.stderr)
sys.exit(12)
"""

_NODE = b"""
const fs = require('node:fs');
const base = process.env.OUTPUTS_DIR;
const data = fs.readFileSync(base + '/report/day/first/data.bin');
if (process.getuid() !== 1000 || data[0] !== 0 || data[1] !== 255) process.exit(91);
fs.writeFileSync(base + '/done.csv', data.subarray(2));
console.log('done');
"""


@pytest.fixture
async def trial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[CommandTrial]:
    assert settings.skill_sandbox_domain.startswith(("127.0.0.1:", "localhost:"))
    assert settings.skill_sandbox_enabled and settings.skill_sandbox_use_server_proxy
    cleanup = skill_sandbox.cleanup_evaluation_sandbox
    trial = CommandTrial(tmp_path, monkeypatch)
    try:
        yield trial
    finally:
        for key, sandbox_id in trial.pending.items():
            assert await cleanup(trial.run_id, trial.trial_id, key, sandbox_id)
    assert not trial.pending, "deletion was not verified"


async def test_new_command_receives_only_verified_outputs_from_the_last_run(
    trial: CommandTrial, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "skill_sandbox_allowed_domains", "example.com")
    trial.skill.update({"scripts/run.py": _PYTHON, "scripts/finish.cjs": _NODE})
    assert await skill_sandbox.evaluation_sandbox_reason(trial.scripts) is None
    first = await trial.execute("python", "scripts/run.py", "one argument")
    assert first["returncode"] == 12, first
    assert first["started"] and first["state"] == "finished"
    assert first["stdout"] == "completed\n" and first["stderr"] == "synthetic error\n"
    assert first["sandbox_id"] in trial.removed.values()
    assert trial.outputs["report/day/first/data.bin"].startswith(b"\x00\xff")
    second = await trial.execute("node", "scripts/finish.cjs")
    assert second["returncode"] == 0, second
    assert second["sandbox_id"] != first["sandbox_id"]
    assert second["sandbox_id"] in trial.removed.values()
    assert trial.outputs["done.csv"] == trial.inputs["sales/day.csv"]
    prior_id = trial.trial_id
    trial.trial_id = uuid4()
    trial.outputs = {}
    trial.inputs = {"other.txt": b"other"}
    trial.skill["scripts/run.py"] = (
        b"from pathlib import Path\n"
        b"assert not list(Path('/workspace/outputs').iterdir())\n"
        b"assert not Path('/workspace/inputs/sales').exists()\n"
        b"assert Path('/workspace/inputs/other.txt').read_text() == 'other'\n"
    )
    third = await trial.execute()
    assert trial.trial_id != prior_id and third["returncode"] == 0, third
    assert third["sandbox_id"] not in {first["sandbox_id"], second["sandbox_id"]}
    assert not trial.outputs


@pytest.mark.parametrize(
    "body",
    [
        "(out/'alias').symlink_to(source)",
        "(out/'alias').hardlink_to(source)",
        "import os; os.mkfifo(out/'pipe')",
        "(out/'nested').symlink_to(out, target_is_directory=True)",
        "(out/'one'/'two'/'three'/'four').mkdir(parents=True)",
        "(out/'big').write_bytes(bytes(1048577))",
        "for n in range(5): (out/str(n)).write_bytes(bytes(1048576))",
        "for n in range(16): (out/str(n)).touch()",
    ],
)
async def test_invalid_output_discards_the_entire_snapshot(trial: CommandTrial, body: str) -> None:
    trial.skill["scripts/run.py"] = (
        "from pathlib import Path\n"
        "out = Path('/workspace/outputs')\n"
        "source = out / 'first'\n"
        "source.write_bytes(b'first')\n" + body
    ).encode()
    with pytest.raises(skill_sandbox.SkillSandboxError, match="^sandbox_error$"):
        await trial.execute()
    assert trial.observations[-1]["returncode"] == 0
    assert not trial.outputs


@pytest.mark.parametrize(
    "change",
    [
        "cancelled",
        "forbidden",
        "policy_stop",
        "consent_revoked",
        "company_block",
        "approval_required",
    ],
)
async def test_changes_after_upload_stop_the_command(
    trial: CommandTrial, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    uploaded = False
    stage = runtime._stage

    async def upload(sandbox, *args):
        nonlocal uploaded
        await stage(sandbox, *args)
        uploaded = True
        run = sandbox.commands.run

        async def reject_user_launch(command, **kwargs):
            assert command != runtime._RUN, "user command launched despite changed permissions"
            return await run(command, **kwargs)

        monkeypatch.setattr(sandbox.commands, "run", reject_user_launch)

    async def authorize(argv):
        if uploaded:
            raise AppError(change, "실행 조건이 변경됐어요.", 409)

    monkeypatch.setattr(runtime, "_stage", upload)
    trial.hooks = replace(trial.hooks, authorize=authorize)
    with pytest.raises(AppError) as rejected:
        await trial.execute()
    assert rejected.value.code == change
    assert trial.removed and not trial.outputs


async def test_actual_in_flight_cancellation_deletes_the_sandbox(
    trial: CommandTrial, monkeypatch: pytest.MonkeyPatch
) -> None:
    trial.skill["scripts/run.py"] = (
        b"import signal, pathlib\n"
        b"pathlib.Path('/workspace/outputs/started').touch()\nsignal.pause()"
    )
    invoke = runtime._invoke
    ready: asyncio.Future[Sandbox] = asyncio.get_running_loop().create_future()

    async def started(sandbox, *args):
        ready.set_result(sandbox)
        return await invoke(sandbox, *args)

    monkeypatch.setattr(runtime, "_invoke", started)
    task = asyncio.create_task(trial.execute())
    try:
        async with asyncio.timeout(90):
            sandbox = await ready
            marker = SearchEntry(path="/workspace/outputs", pattern="started")
            while not await sandbox.files.search(marker):
                assert not task.done(), task.result()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert sandbox.id in trial.removed.values()
    assert not trial.outputs


async def test_deletion_is_retried_by_the_actual_provider_key(
    trial: CommandTrial, monkeypatch: pytest.MonkeyPatch
) -> None:
    cleanup = skill_sandbox.cleanup_evaluation_sandbox
    monkeypatch.setattr(skill_sandbox, "cleanup_evaluation_sandbox", AsyncMock(return_value=False))
    with pytest.raises(skill_sandbox.SkillSandboxError, match="^sandbox_error$"):
        await trial.execute()
    key, sandbox_id = next(iter(trial.pending.items()))
    assert sandbox_id and not trial.outputs
    assert not await cleanup(uuid4(), trial.trial_id, key, sandbox_id)
    assert await cleanup(trial.run_id, trial.trial_id, key, None, require_match=True)
    assert not await cleanup(trial.run_id, trial.trial_id, key, sandbox_id, require_match=True)
    assert await trial.release(key)


async def test_only_minimal_environment_reaches_the_command(
    trial: CommandTrial, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = "MOLDY_EVALUATION_TEST_MARKER"
    probe = runtime._RUN.replace("/usr/bin/env -i ", f"/usr/bin/env -i {marker}=synthetic ")
    assert probe != runtime._RUN
    monkeypatch.setattr(runtime, "_RUN", probe)
    trial.skill["scripts/run.py"] = f"import os\nprint('{marker}' in os.environ)".encode()
    result = await trial.execute()
    assert result["returncode"] == 0, result
    assert result["stdout"].strip() == "False", "command inherited the synthetic launcher marker"


async def test_at_limit_outputs_are_accepted(trial: CommandTrial) -> None:
    trial.skill["scripts/run.py"] = b"""
import pathlib
out = pathlib.Path('/workspace/outputs/one/two/three')
out.mkdir(parents=True)
for n in range(16):
    (out / str(n)).write_bytes(bytes(1048576 if n < 4 else 0))
"""
    assert (await trial.execute())["returncode"] == 0
    assert trial.outputs["one/two/three/15"] == b""
    assert len(trial.outputs["one/two/three/0"]) == 1048576
    assert sum(map(len, trial.outputs.values())) == 4194304


async def test_long_multibyte_streams_are_bounded_and_complete(trial: CommandTrial) -> None:
    trial.skill["scripts/run.py"] = (
        "import sys\nprint('글' * 10000)\nprint('만' * 10000, file=sys.stderr)".encode()
    )
    result = await trial.execute()
    assert result["returncode"] == 0
    assert result["stdout"] == "글" * (8192 // 3) + "\n[출력 일부 생략]"
    assert result["stderr"] == "만" * (8192 // 3) + "\n[출력 일부 생략]"


async def test_timed_out_command_is_stopped_before_file_collection(trial: CommandTrial) -> None:
    trial.descriptor.execution_profile = {"timeout_seconds": 5}
    trial.skill["scripts/run.py"] = (
        b"import pathlib, signal\n"
        b"pathlib.Path('/workspace/outputs/progress').write_text('started')\n"
        b"signal.pause()"
    )
    result = await trial.execute()
    assert result["started"] and result["state"] == "timed_out"
    assert result["returncode"] is None
    assert trial.outputs["progress"] == b"started"
    assert result["sandbox_id"] in trial.removed.values()


async def test_files_are_not_published_while_a_worker_is_still_running(
    trial: CommandTrial,
) -> None:
    trial.skill["scripts/run.py"] = (
        b"import pathlib, subprocess, sys\n"
        b"subprocess.Popen([sys.executable,'scripts/worker.py'], "
        b"stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        b"pathlib.Path('/workspace/outputs/incomplete').touch()\n"
    )
    trial.skill["scripts/worker.py"] = b"import signal\nsignal.pause()"
    with pytest.raises(skill_sandbox.SkillSandboxError, match="^sandbox_error$"):
        await trial.execute()
    assert trial.observations[-1]["returncode"] == 0
    assert not trial.outputs
