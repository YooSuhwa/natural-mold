"""OpenSandbox operations for an authorized, credential-free goal workspace."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shlex
import stat
import tempfile
from datetime import timedelta
from pathlib import Path, PurePosixPath
from uuid import UUID

from opensandbox import Sandbox, SandboxManager
from opensandbox.models.execd import RunCommandOpts
from opensandbox.models.filesystem import MoveEntry, SetPermissionEntry, WriteEntry

from app.agent_runtime import skill_sandbox
from app.agent_runtime.sandbox_contract import valid_output_name as valid_output_name
from app.agent_runtime.skill_sandbox import (
    MAX_OUTPUT_FILE_BYTES,
    MAX_OUTPUT_TOTAL_BYTES,
    OUTPUT_DIR,
    SKILL_DIR,
    SkillSandboxError,
)
from app.config import settings

WORK_DIR = "/workspace/intermediate"
_EXPORT = "/workspace/.moldy-export"


def goal_workspace_metadata(workspace_id: UUID) -> dict[str, str]:
    return {"app": "moldy", "kind": "goal_workspace", "workspace_id": str(workspace_id)}


def _standby_image() -> dict[str, str]:
    digest = settings.skill_sandbox_image.removeprefix("sha256:")
    return {"image_sha256_a": digest[:32], "image_sha256_b": digest[32:]}


async def create_empty(
    workspace_id: UUID, lifetime: timedelta, timeout_seconds: float = 60, *, standby: bool = False
) -> Sandbox:
    """Prepare the same isolated runtime as a cold start, without any skill or user files."""
    metadata = goal_workspace_metadata(workspace_id)
    if standby:
        metadata["standby"] = "true"
        metadata.update(_standby_image())
    return await Sandbox.create(
        settings.skill_sandbox_image,
        connection_config=skill_sandbox.connection_config(timeout_seconds),
        network_policy=skill_sandbox.network_policy(()),
        resource={"cpu": settings.skill_sandbox_cpu, "memory": settings.skill_sandbox_memory},
        metadata=metadata,
        timeout=lifetime,
        ready_timeout=timedelta(seconds=60),
    )


async def open_workspace(
    *,
    workspace_id: UUID,
    action: str,
    provider_id: str | None,
    timeout_seconds: float,
    retention_seconds: int | None = None,
) -> Sandbox:
    lifetime = timedelta(
        seconds=max(
            (retention_seconds or settings.goal_sandbox_retention_seconds) + 120,
            timeout_seconds + 300,
        )
    )
    if action == "create":
        return await create_empty(workspace_id, lifetime, timeout_seconds)
    if action not in {"resume", "connect", "warm"} or provider_id is None:
        raise SkillSandboxError("goal workspace is unavailable.")
    connection = skill_sandbox.connection_config(timeout_seconds)
    async with await SandboxManager.create(connection_config=connection) as manager:
        info = await manager.get_sandbox_info(provider_id)
        expected = goal_workspace_metadata(workspace_id)
        if action == "warm":
            expected.update(_standby_image())
        if info.id != provider_id or not all(
            (info.metadata or {}).get(key) == value for key, value in expected.items()
        ):
            raise SkillSandboxError("goal workspace identity changed.")
    open_call = Sandbox.resume if action == "resume" else Sandbox.connect
    sandbox = await open_call(
        provider_id, connection_config=skill_sandbox.connection_config(timeout_seconds)
    )
    try:
        if action == "warm":
            policy = await sandbox.get_egress_policy()
            if sandbox.id != provider_id or policy.default_action != "deny" or policy.egress:
                raise SkillSandboxError("standby runtime changed.")
        await sandbox.renew(lifetime)
    except BaseException:
        await sandbox.close()
        raise
    return sandbox


async def _local_helper(sandbox: Sandbox, command: str) -> str:
    """Run a trusted workspace helper on the bundled Docker execd.

    Foreground streams in execd 1.1.0 stay open for a second after completion.
    Background launch only acknowledges acceptance. Verify the actual exit and
    read the complete log before proceeding. Never retry an ambiguous launch.
    """
    failure = "goal workspace files could not be verified."
    try:
        async with asyncio.timeout(35):
            opts = RunCommandOpts(background=True, timeout=timedelta(seconds=30))
            job = await sandbox.commands.run(command, opts=opts)
            if not job.id or job.error is not None:
                raise SkillSandboxError(failure)
            delay = 0.01
            while True:
                status = await sandbox.commands.get_command_status(job.id)
                if status.id != job.id or status.running is None:
                    raise SkillSandboxError(failure)
                if not status.running:
                    break
                await asyncio.sleep(delay)
                delay = min(delay * 2, 0.25)
            if status.exit_code != 0 or status.error:
                raise SkillSandboxError(failure)
            logs = await sandbox.commands.get_background_command_logs(job.id)
            if logs.cursor != len(logs.content.encode()):
                raise SkillSandboxError(failure)
            return logs.content
    except TimeoutError as exc:
        raise SkillSandboxError(failure) from exc


async def _checked(sandbox: Sandbox, command: str) -> str:
    if settings.personal_docker:
        return await _local_helper(sandbox, command)
    result = await sandbox.commands.run(command)
    if result.exit_code != 0:
        raise SkillSandboxError("goal workspace files could not be verified.")
    return "".join(f"{message.text}\n" for message in result.logs.stdout)


_PACKAGE_ROOT = "/workspace/.moldy-skills"


_CHECK_IDLE = """
import pathlib
for status in pathlib.Path('/proc').glob('[0-9]*/status'):
    try:
        lines = status.read_text().splitlines()
    except FileNotFoundError:
        continue
    if any(line.startswith('Uid:') and '1000' in line.split()[1:] for line in lines):
        raise SystemExit(1)
"""


async def prepare_workspace(
    sandbox: Sandbox, files: list[tuple[str, bytes]], *, new: bool, skill_hash: str
) -> None:
    """Select one measured skill's immutable code, preserving only the goal's intermediate files."""
    if not re.fullmatch(r"[0-9a-f]{64}", skill_hash):
        raise SkillSandboxError("goal workspace skill digest is invalid.")
    package = f"{_PACKAGE_ROOT}/{skill_hash}"
    ready = f"{package}.ready"
    staging = f"{package}.upload"

    prepare = [shlex.join(["python", "-I", "-c", _CHECK_IDLE])]
    if new:
        prepare += [
            f"install -d -m 0755 /workspace {_PACKAGE_ROOT}",
            f"install -d -m 0700 -o 1000 -g 1000 {WORK_DIR} {OUTPUT_DIR}",
        ]
    prepare += [
        f"if test -f {ready}; then test -d {package} && status=cached; "
        f"else test ! -e {package} && mkdir -m 0700 {staging} && status=upload; fi",
        f"ln -sfnT {package} {SKILL_DIR}",
        f"find {OUTPUT_DIR} -mindepth 1 -delete",
        'echo "$status"',
    ]
    status = (await _checked(sandbox, " && ".join(prepare))).strip()
    if status == "cached":
        return
    if status != "upload":
        raise SkillSandboxError("goal workspace skill package is unavailable.")
    await stage_readonly(sandbox, staging, files)
    await sandbox.files.move_files([MoveEntry(source=staging, destination=package)])
    await sandbox.files.write_file(ready, b"ready", mode=444, owner="root", group="root")


async def stage_readonly(sandbox: Sandbox, staging: str, files: list[tuple[str, bytes]]) -> None:
    entries = []
    directories = {staging}
    for name, content in files:
        path = PurePosixPath(name)
        if path.is_absolute() or not path.name or ".." in path.parts:
            raise SkillSandboxError("goal workspace package path is invalid.")
        entries.append(
            WriteEntry(path=f"{staging}/{path}", data=content, mode=555, owner="root", group="root")
        )
        directories.update(f"{staging}/{parent}" for parent in path.parents if parent.name)
    if entries:
        await sandbox.files.write_files(entries)
    await sandbox.files.set_permissions(
        [
            SetPermissionEntry(path=d, mode=555, owner="root", group="root")
            for d in sorted(directories)
        ]
    )


_SNAPSHOT = """
import hashlib, json, os, shutil, stat, sys
source, target, per_file, total_limit, file_limit, depth = sys.argv[1:]
shutil.rmtree(target, ignore_errors=True)
os.mkdir(target, 0o700)
result = {}
total = 0
directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
def snapshot(d, prefix, remaining):
    global total
    for entry in os.scandir(d):
        name = prefix + entry.name
        if not entry.is_file(follow_symlinks=False):
            if not int(depth):
                continue
            if remaining == 0 or not entry.is_dir(follow_symlinks=False):
                raise ValueError('invalid output')
            subdir = os.open(entry.name, directory, dir_fd=d)
            try:
                if os.fstat(subdir).st_uid != 1000:
                    raise ValueError('unowned directory')
                snapshot(subdir, name + '/', remaining - 1)
            finally:
                os.close(subdir)
            continue
        fd = os.open(entry.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=d)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != 1000:
                raise ValueError('unowned output')
            if info.st_size > int(per_file) or info.st_size + total > int(total_limit):
                raise ValueError('output size')
            digest = hashlib.sha256()
            size = 0
            export = str(len(result)) if int(depth) else entry.name
            with open(os.path.join(target, export), 'xb') as out:
                while chunk := stream.read(65536):
                    size += len(chunk)
                    if size > info.st_size:
                        raise ValueError('changed output')
                    out.write(chunk)
                    digest.update(chunk)
            after = os.fstat(stream.fileno())
            if (size != info.st_size or after.st_size != size or after.st_nlink != 1
                    or after.st_mtime_ns != info.st_mtime_ns):
                raise ValueError('changed output')
            total += size
            result[name] = [size, digest.hexdigest()]
            if len(result) > int(file_limit):
                raise ValueError('too many outputs')
d = os.open(source, directory)
try:
    snapshot(d, '', int(depth))
finally:
    os.close(d)
print(json.dumps(result, ensure_ascii=True))
"""


async def collect_outputs(
    sandbox: Sandbox, *, inputs: dict[str, bytes] | None = None, evaluation: bool = False
) -> dict[str, bytes]:
    per_file = min(1 << 20, MAX_OUTPUT_FILE_BYTES) if evaluation else MAX_OUTPUT_FILE_BYTES
    total_limit = min(4 << 20, MAX_OUTPUT_TOTAL_BYTES) if evaluation else MAX_OUTPUT_TOTAL_BYTES
    file_limit = 16 if evaluation else 1024
    command = shlex.join(
        [
            "python",
            "-I",
            "-c",
            _CHECK_IDLE + _SNAPSHOT,
            OUTPUT_DIR,
            _EXPORT,
            str(per_file),
            str(total_limit),
            str(file_limit),
            "3" if evaluation else "0",
        ]
    )
    result = await _checked(sandbox, command)
    try:
        entries = json.loads(result)
    except (ValueError, TypeError) as exc:
        raise SkillSandboxError("goal workspace output manifest is invalid.") from exc
    if not isinstance(entries, dict) or len(entries) > file_limit:
        raise SkillSandboxError("goal workspace output manifest is invalid.")
    files: dict[str, bytes] = {}
    size_total = 0
    seen: dict[str, str] = {}
    for index, (name, expected) in enumerate(entries.items()):
        if evaluation:
            from app.skills.package_hash import PackageHashError, register_path

            try:
                if (
                    register_path(seen, name) != name
                    or name.count("/") > 3
                    or not all(valid_output_name(part) for part in name.split("/"))
                ):
                    raise SkillSandboxError("sandbox_error")
                name.encode()
            except (PackageHashError, UnicodeError):
                raise SkillSandboxError("sandbox_error") from None
        if (
            (not evaluation and not valid_output_name(name))
            or not isinstance(expected, list)
            or len(expected) != 2
            or type(expected[0]) is not int
            or not 0 <= expected[0] <= per_file
        ):
            raise SkillSandboxError("goal workspace output manifest is invalid.")
        size_total += expected[0]
        if size_total > total_limit:
            raise SkillSandboxError("goal workspace output limit exceeded.")
        if (
            inputs
            and name in inputs
            and len(inputs[name]) == expected[0]
            and hashlib.sha256(inputs[name]).hexdigest() == expected[1]
        ):
            continue
        export = str(index) if evaluation else name
        content = await sandbox.files.read_bytes(f"{_EXPORT}/{export}")
        if len(content) != expected[0] or hashlib.sha256(content).hexdigest() != expected[1]:
            raise SkillSandboxError("goal workspace output changed during collection.")
        files[name] = content
    return files


def output_manifest(files: dict[str, bytes]) -> dict[str, str]:
    return {name: hashlib.sha256(content).hexdigest() for name, content in files.items()}


def publish_outputs(directory: Path, files: dict[str, bytes]) -> None:
    """Publish to the server-resolved directory. A retried receipt never overwrites a newer file."""
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink():
        raise SkillSandboxError("goal output directory is invalid.")
    for name, content in files.items():
        if not valid_output_name(name):
            raise SkillSandboxError("goal workspace output filename is invalid.")
        target = directory / name
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".goal-output-") as staging:
            staging.write(content)
            staging.flush()
            os.fsync(staging.fileno())
            try:
                os.link(staging.name, target)
            except FileExistsError:
                try:
                    descriptor = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                except OSError as exc:
                    raise SkillSandboxError(
                        "goal workspace output path conflicts with an existing file."
                    ) from exc
                with os.fdopen(descriptor, "rb") as existing:
                    info = os.fstat(existing.fileno())
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_size != len(content)
                        or hashlib.file_digest(existing, "sha256").digest()
                        != hashlib.sha256(content).digest()
                    ):
                        raise SkillSandboxError(
                            "goal workspace output filename is already in use."
                        ) from None
