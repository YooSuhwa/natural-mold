"""The last output may arrive after execd has announced completion."""

import asyncio
import base64
import hashlib
import shlex
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agent_runtime import skill_sandbox as skill


def _frames() -> list[str]:
    # Split a UTF-8 character across chunks. Marker-like user text is just data.
    data = "끝".encode()
    chunks = [("O", b"=fake\n\0" + data[:1]), ("E", b"error\nlast"), ("O", data[1:])]
    lines = [tag + base64.b64encode(chunk).decode() for tag, chunk in chunks]
    digest = hashlib.sha256("".join(line + "\n" for line in lines).encode()).hexdigest()
    return [*lines, f"={digest}:9"]


def _sandbox(lines: list[str], *, delayed: bool = False) -> AsyncMock:
    sandbox = AsyncMock()
    sandbox.commands.get_command_status.return_value = SimpleNamespace(
        id="test", running=False, exit_code=9
    )

    async def run(command: str, *, opts: object, handlers: SimpleNamespace) -> SimpleNamespace:
        await handlers.on_init(SimpleNamespace(id="test"))
        if delayed:
            await handlers.on_error(SimpleNamespace(value="9"))
        for line in lines:
            await handlers.on_stdout(SimpleNamespace(text=line, is_error=False))
        if delayed:
            try:
                await asyncio.Event().wait()  # Simulate the SDK waiting for stream EOF.
            finally:
                await sandbox.closed()
        await handlers.on_error(SimpleNamespace(value="9"))
        return SimpleNamespace(exit_code=9)

    sandbox.commands.run.side_effect = run
    return sandbox


async def _invoke(sandbox: AsyncMock) -> skill.SkillRunResult:
    return await skill.run_command(
        sandbox,
        [sys.executable, "scripts/run.py", "one 'argument'"],
        {"HOME": skill.SKILL_DIR},
        5,
        verified_stream=True,
    )


@pytest.mark.parametrize("delayed", [True, False])
async def test_verified_receipt_survives_either_event_order(delayed: bool) -> None:
    sandbox = _sandbox(_frames(), delayed=delayed)
    result = await asyncio.wait_for(_invoke(sandbox), timeout=2)
    assert result == skill.SkillRunResult("=fake\n\0끝", "error\nlast", 9)
    command = sandbox.commands.run.await_args
    opts = command.kwargs["opts"]
    assert not opts.background and opts.uid == opts.gid == 1000
    assert opts.working_directory == skill.SKILL_DIR and opts.timeout.total_seconds() == 5
    assert opts.envs == {"HOME": skill.SKILL_DIR}
    assert shlex.split(command.args[0])[-3:] == ["python", "scripts/run.py", "one 'argument'"]
    if delayed:
        sandbox.commands.get_command_status.assert_awaited_once_with("test")
        sandbox.closed.assert_awaited_once()


@pytest.mark.parametrize(
    "fault", ["stdout", "stderr", "duplicate", "reordered", "malformed", "missing", "code", "extra"]
)
async def test_incomplete_output_fails_without_replaying(fault: str) -> None:
    lines = _frames()
    if fault == "stdout":
        del lines[0]
    elif fault == "stderr":
        del lines[1]
    elif fault == "duplicate":
        lines.insert(1, lines[0])
    elif fault == "reordered":
        lines[1], lines[2] = lines[2], lines[1]
    elif fault == "malformed":
        lines[1] = "E**"
    elif fault == "missing":
        lines.pop()
    elif fault == "code":
        lines[-1] = lines[-1][:-1] + "0"
    else:
        lines.append(lines[0])
    sandbox = _sandbox(lines)
    with pytest.raises(skill.SkillSandboxError):
        await _invoke(sandbox)
    sandbox.commands.run.assert_awaited_once()


@pytest.mark.parametrize(
    ("field", "value"), [("id", "other"), ("running", True), ("exit_code", None), ("exit_code", 0)]
)
async def test_unconfirmed_exit_cannot_release_stream(field: str, value: object) -> None:
    sandbox = _sandbox(_frames(), delayed=True)
    setattr(sandbox.commands.get_command_status.return_value, field, value)
    with pytest.raises(skill.SkillSandboxError):
        await _invoke(sandbox)
    sandbox.closed.assert_awaited_once()
    sandbox.commands.run.assert_awaited_once()


async def test_external_cancellation_closes_the_response() -> None:
    sandbox = _sandbox(_frames(), delayed=True)
    checking = asyncio.Event()

    async def wait_for_status(job_id: str) -> None:
        checking.set()
        await asyncio.Event().wait()

    sandbox.commands.get_command_status.side_effect = wait_for_status
    task = asyncio.create_task(_invoke(sandbox))
    await asyncio.wait_for(checking.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    sandbox.closed.assert_awaited_once()
    sandbox.commands.run.assert_awaited_once()
