from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import shlex
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from opensandbox import Sandbox
from opensandbox.exceptions import SandboxException
from opensandbox.models.execd import RunCommandOpts
from opensandbox.models.filesystem import WriteEntry

from app.agent_runtime import skill_sandbox
from app.agent_runtime.evaluation_sandbox_policy import EvaluationSandboxHooks, EvaluationWorkspace
from app.agent_runtime.goal_sandbox_provider import (
    _CHECK_IDLE,
    _checked,
    collect_outputs,
    stage_readonly,
)
from app.agent_runtime.sandbox_contract import OUTPUT_DIR, SkillSandboxError
from app.agent_runtime.skill_sandbox import SANDBOX_UID, SKILL_DIR
from app.cancel_deferred import finish_then_cancel
from app.exceptions import AppError

_INPUTS = "/workspace/inputs"
_REQUEST = "/workspace/.moldy-evaluation.json"
_RUNNER = """
import base64, datetime, json, os, selectors, signal, subprocess, time
if os.getuid() != 1000 or os.getgid() != 1000:
    raise SystemExit(1)
with open('/workspace/.moldy-evaluation.json', 'rb') as source:
    request = json.load(source)
env = dict(PATH='/usr/local/bin:/usr/bin:/bin', LANG='C.UTF-8', HOME='/workspace/skill',
           PYTHONDONTWRITEBYTECODE='1', NODE_PATH='/app/backend/skill-node/node_modules',
           PYTHONPATH='/workspace/skill', INPUTS_DIR='/workspace/inputs',
           OUTPUTS_DIR='/workspace/outputs', SKILL_OUTPUT_DIR='/workspace/outputs')
argv = request['argv']
argv[0] = {'python':'/usr/local/bin/python', 'node':'/usr/local/bin/node'}[argv[0]]
limit = time.monotonic() + request['timeout']
child = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, start_new_session=True)
started = datetime.datetime.now(datetime.UTC).isoformat()
streams = [bytearray(), bytearray()]
try:
    with selectors.DefaultSelector() as selector:
        selector.register(child.stdout, selectors.EVENT_READ, streams[0])
        selector.register(child.stderr, selectors.EVENT_READ, streams[1])
        while selector.get_map():
            remaining = limit - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            for key, _ in selector.select(remaining):
                data = os.read(key.fd, 16384)
                if not data:
                    selector.unregister(key.fd)
                else:
                    key.data.extend(data[:8193 - len(key.data)])
    code = child.wait(timeout=max(0, limit - time.monotonic()))
except (TimeoutError, subprocess.TimeoutExpired):
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    child.wait()
    code = None
print(json.dumps([started, code, *(base64.b64encode(s).decode('ascii') for s in streams)]))
"""
_RUN = shlex.join(
    ["exec", "/usr/bin/env", "-i", "/usr/local/bin/python", "-I", "-S", "-c", _RUNNER]
)

_VERIFY = """
import hashlib, json, os, pathlib
def tree(path, readonly):
    root = pathlib.Path(path)
    digest = hashlib.sha256()
    for item in [root, *sorted(root.rglob('*'), key=lambda p:p.as_posix())]:
        if item.is_symlink() or item.stat().st_uid != 0:
            raise ValueError('unknown owner')
        if readonly:
            if item.stat().st_mode & 0o222:
                raise ValueError('writable')
        else:
            os.chown(item, 1000, 1000)
            item.chmod(0o700 if item.is_dir() else 0o600)
        if item.is_dir():
            continue
        if not item.is_file() or item.stat().st_nlink != 1:
            raise ValueError('invalid file')
        digest.update(item.relative_to(root).as_posix().encode() + bytes(1))
        digest.update(str(item.stat().st_size).encode() + bytes(1))
        with item.open('rb') as stream:
            digest.update(hashlib.file_digest(stream, 'sha256').hexdigest().encode() + bytes(1))
    return digest.hexdigest()
request = pathlib.Path('/workspace/.moldy-evaluation.json')
for item in (request.parent, request):
    if item.is_symlink() or item.stat().st_uid != 0 or item.stat().st_mode & 0o022:
        raise ValueError('invalid request permissions')
if not request.is_file() or request.stat().st_nlink != 1:
    raise ValueError('invalid request')
with request.open('rb') as stream:
    command = hashlib.file_digest(stream, 'sha256').hexdigest()
print(json.dumps([tree('/workspace/skill', True), tree('/workspace/inputs', True),
                  tree('/workspace/outputs', False), command]))
"""


async def _stage(
    sandbox: Sandbox, workspace: EvaluationWorkspace, argv: list[str], timeout_seconds: float
) -> None:
    from app.skills.package_hash import PackageHashError, digest_package_files, register_path

    workspace.verify()
    trees = [
        sorted(area.items()) for area in (workspace.skill, workspace.inputs, workspace.outputs)
    ]
    for tree in trees:
        seen: dict[str, str] = {}
        try:
            if any(register_path(seen, name) != name for name, _ in tree):
                raise SkillSandboxError("sandbox_error")
        except PackageHashError:
            raise SkillSandboxError("sandbox_error") from None
    if argv[1] not in dict(trees[0]):
        raise SkillSandboxError("sandbox_error")
    payload = json.dumps({"argv": argv, "timeout": timeout_seconds}).encode()
    expected = [digest_package_files(tree) for tree in trees] + [
        hashlib.sha256(payload).hexdigest()
    ]
    await _checked(
        sandbox,
        f"install -d -m 0755 /workspace && install -d -m 0700 {SKILL_DIR} {_INPUTS} {OUTPUT_DIR}",
    )
    await stage_readonly(sandbox, SKILL_DIR, trees[0])
    await stage_readonly(sandbox, _INPUTS, trees[1])
    entries = [
        WriteEntry(path=f"{OUTPUT_DIR}/{name}", data=data, mode=600, owner="root", group="root")
        for name, data in trees[2]
    ]
    entries.append(WriteEntry(path=_REQUEST, data=payload, mode=444, owner="root", group="root"))
    await sandbox.files.write_files(entries)
    command = shlex.join(["python", "-I", "-S", "-c", _CHECK_IDLE + _VERIFY])
    result = await _checked(sandbox, command)
    if json.loads(result) != expected:
        raise SkillSandboxError("sandbox_error")


def _stream(raw: str) -> str:
    data = base64.b64decode(raw, validate=True)
    if len(data) > 8192:
        return data[:8192].decode(errors="ignore") + "\n[출력 일부 생략]"
    return data.decode(errors="replace")


async def _invoke(
    sandbox: Sandbox,
    workspace: EvaluationWorkspace,
    argv: list[str],
    timeout_seconds: float,
    authorize: Callable[[list[str]], Awaitable[None]],
) -> dict[str, Any]:
    opts = RunCommandOpts(
        working_directory=SKILL_DIR,
        timeout=timedelta(seconds=timeout_seconds + 30),
        uid=SANDBOX_UID,
        gid=SANDBOX_UID,
    )
    await authorize(list(argv))
    workspace.verify()
    if not skill_sandbox.evaluation_sandbox_enabled():
        raise SkillSandboxError("sandbox_unavailable")
    async with asyncio.timeout(timeout_seconds + 30):
        result = await sandbox.commands.run(_RUN, opts=opts)
    if result.exit_code != 0 or result.error is not None or len(result.logs.stdout) != 1:
        raise SkillSandboxError("sandbox_error")
    started, code, stdout, stderr = json.loads(result.logs.stdout[0].text)
    if code is not None and type(code) is not int:
        raise SkillSandboxError("sandbox_error")
    return {
        "skill": workspace.slug,
        "argv": list(argv),
        "state": "timed_out" if code is None else "finished",
        "returncode": code,
        "stdout": _stream(stdout),
        "stderr": _stream(stderr),
        "started": True,
        "started_at": datetime.fromisoformat(started).isoformat(),
        "completed_at": datetime.now(UTC).isoformat(),
        "sandbox_id": sandbox.id,
    }


@asynccontextmanager
async def _attempt(
    workspace: EvaluationWorkspace,
    hooks: EvaluationSandboxHooks,
    argv: list[str],
    timeout_seconds: float,
) -> AsyncIterator[tuple[Sandbox | None, UUID]]:
    resource_key = uuid4()
    await hooks.authorize(list(argv))
    sandbox: Sandbox | None = None
    reserved = False
    may_exist = False

    async def reserve() -> None:
        nonlocal reserved
        if await hooks.reserve(resource_key) is not True:
            raise AppError("evaluation_changed", "실행 권한이 변경됐어요.", 409)
        reserved = True

    async def create() -> None:
        nonlocal sandbox, may_exist
        may_exist = True
        try:
            sandbox = await skill_sandbox.create_evaluation_sandbox(
                workspace, resource_key, timeout_seconds
            )
        except SandboxException as exc:
            if not skill_sandbox.at_capacity(exc):
                raise
            may_exist = False
            return
        if await hooks.bind(resource_key, sandbox.id) is not True:
            raise AppError("evaluation_changed", "실행 권한이 변경됐어요.", 409)

    async def dispose() -> bool:
        try:
            if may_exist and not await skill_sandbox.cleanup_evaluation_sandbox(
                workspace.run_id,
                workspace.trial_id,
                resource_key,
                sandbox.id if sandbox else None,
                require_match=sandbox is None,
            ):
                return False
            return await hooks.release(resource_key) is True
        finally:
            if sandbox is not None:
                await sandbox.close()

    try:
        await finish_then_cancel(reserve())
        await finish_then_cancel(create())
        yield sandbox, resource_key
    finally:
        disposed = not reserved or await finish_then_cancel(dispose())
    if not disposed:
        raise SkillSandboxError("sandbox_error")


@asynccontextmanager
async def _isolated(
    workspace: EvaluationWorkspace,
    hooks: EvaluationSandboxHooks,
    argv: list[str],
    timeout_seconds: float,
) -> AsyncIterator[tuple[Sandbox, UUID]]:
    for _ in range(2):
        async with _attempt(workspace, hooks, argv, timeout_seconds) as (sandbox, key):
            if sandbox is not None:
                yield sandbox, key
                return
    raise SkillSandboxError("sandbox_error")


async def run_evaluation_sandbox(
    workspace: EvaluationWorkspace,
    hooks: EvaluationSandboxHooks,
    argv: list[str],
    timeout_seconds: float,
    observer: Callable[[dict[str, Any]], None] | None,
) -> dict[str, Any]:
    if not workspace.has_skill or not skill_sandbox.valid_evaluation_command(
        argv, workspace.scripts
    ):
        raise SkillSandboxError("sandbox_error")
    try:
        async with _isolated(workspace, hooks, argv, timeout_seconds) as (sandbox, key):
            await skill_sandbox.check_evaluation_sandbox(sandbox, workspace, key)
            await _stage(sandbox, workspace, argv, timeout_seconds)
            await skill_sandbox.check_evaluation_sandbox(sandbox, workspace, key)
            observation = await _invoke(sandbox, workspace, argv, timeout_seconds, hooks.authorize)
            if observer:
                observer(observation.copy())
            files = await collect_outputs(sandbox, evaluation=True)
        workspace.replace_outputs(files)
    except (SandboxException, OSError, ValueError, TypeError, SkillSandboxError):
        raise SkillSandboxError("sandbox_error") from None
    return observation
