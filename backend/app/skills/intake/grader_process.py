from __future__ import annotations

import asyncio
import contextlib
import ctypes
import json
import os
import shutil
import signal
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from . import grader_child

IMAGE = "python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
RUNNER = Path(grader_child.__file__).resolve()
TIME_LIMIT = 30
MAX_INPUT = 8 * 1024 * 1024


class GraderError(Exception):
    pass


def _launch(mode: str, name: str) -> list[str]:
    if (
        mode not in {"score", "regex"}
        or not RUNNER.is_file()
        or RUNNER.is_symlink()
        or not os.access(RUNNER, os.R_OK)
    ):
        raise GraderError
    grader_child.verified_sources()
    flags = ["-I", "-S", "-B"]
    if sys.platform == "linux":
        return [sys.executable, *flags, str(RUNNER), mode]
    docker = shutil.which("docker")
    if sys.platform != "darwin" or not docker:
        raise GraderError
    entry = "/backend/app/skills/intake/grader_child.py"
    vendor = grader_child.VENDOR
    memory = "256m" if mode == "regex" else "384m"
    return [
        docker,
        "run",
        "--rm",
        "--init",
        "--interactive",
        "--name",
        name,
        "--pull=never",
        "--network=none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--log-driver=none",
        "--cpus=1",
        "--pids-limit=16",
        f"--memory={memory}",
        f"--memory-swap={memory}",
        "--user=65534:65534",
        "--workdir=/work",
        "--tmpfs=/work:rw,nodev,nosuid,noexec,size=16m",
        "--mount",
        f"type=bind,source={RUNNER},target={entry},readonly",
        "--mount",
        f"type=bind,source={vendor},target=/backend/vendor/{vendor.name},readonly",
        "--entrypoint=/usr/bin/env",
        IMAGE,
        "-i",
        "/usr/local/bin/python",
        *flags,
        entry,
        mode,
    ]


def _local_image() -> bool:
    import httpx

    transport = httpx.HTTPTransport(uds="/var/run/docker.sock", trust_env=False)
    url = f"http://localhost/images/{IMAGE}/json"
    try:
        with (
            httpx.Client(transport=transport, trust_env=False, timeout=5.0) as client,
            client.stream("GET", url) as response,
        ):
            return response.status_code == 200
    except httpx.HTTPError:
        return False


def configured() -> bool:
    try:
        command = _launch("score", "moldy-grader-probe")
        if command[1] == "run":
            return _local_image()
        library = ctypes.CDLL("libseccomp.so.2")
        return os.access(command[0], os.X_OK) and callable(library.seccomp_load)
    except (GraderError, OSError, ValueError, AttributeError):
        return False


async def _abort(process: asyncio.subprocess.Process, command: list[str], name: str) -> None:
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    if process.stdout is not None:
        await process.stdout.read()
    await process.wait()
    if command[1] == "run":
        cleanup = await asyncio.create_subprocess_exec(
            command[0],
            "rm",
            "--force",
            name,
            env={},
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(cleanup.wait(), TIME_LIMIT)
        except TimeoutError:
            cleanup.kill()
            await cleanup.wait()
            raise


async def _exchange(command: list[str], name: str, data: bytes, directory: str) -> bytes:
    start = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *command,
            env={},
            cwd=directory,
            start_new_session=True,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=grader_child.MAX_OUTPUT,
        )
    )
    try:
        proc = await asyncio.shield(start)
    except asyncio.CancelledError:
        await _abort(await start, command, name)
        raise
    try:
        if proc.stdin is None or proc.stdout is None:
            raise GraderError
        proc.stdin.write(data)
        proc.stdin.close()
        try:
            await proc.stdout.readexactly(grader_child.MAX_OUTPUT + 1)
        except asyncio.IncompleteReadError as exc:
            if await proc.wait() == 0:
                return exc.partial
        raise GraderError
    finally:
        if proc.returncode is None:
            await _abort(proc, command, name)


def _unique(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise GraderError
    return obj


async def invoke(mode: str, request: dict, deadline: float) -> dict:
    if asyncio.get_running_loop().time() >= deadline:
        raise GraderError
    name = "moldy-grader-" + uuid4().hex
    try:
        async with asyncio.timeout_at(deadline):
            data = json.dumps(request, ensure_ascii=False, allow_nan=False).encode()
            if len(data) > MAX_INPUT:
                raise GraderError
            command = await asyncio.to_thread(_launch, mode, name)
            with TemporaryDirectory(prefix="moldy-grader-") as directory:
                raw = await _exchange(command, name, data, directory)
            result = json.loads(raw.decode(), object_pairs_hook=_unique)
            if not isinstance(result, dict):
                raise GraderError
            return result
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        raise GraderError from exc
