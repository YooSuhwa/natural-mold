"""One disposable, read-only package per invocation. No credential or network fallback."""

import asyncio
import csv
import io
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app.chat_recovery.fence import open_run_session
from app.services import document_images
from app.services.document_studio import sources
from app.skills.execution.execution_plans import require

LIMIT = 1048576


def validate(cmd: tuple[str, ...], spec: dict) -> list[str]:
    if not spec:
        require(len(cmd) == 2)
        return []
    pattern = spec.get("argv")
    require(
        pattern == ["python", cmd[1], "--input", "{input}", "--output", "{output}"]
        and len(cmd) == 6
        and cmd[2] == "--input"
        and cmd[4] == "--output"
    )
    for key in ("inputs", "outputs"):
        entries = spec.get(key)
        require(
            isinstance(entries, list)
            and len(entries) == 1
            and entries[0]["type"] == "text/csv"
            and entries[0]["max_count"] == 1
            and entries[0]["max_bytes"] == LIMIT
        )
    require(spec["outputs"][0]["new_only"] is True and spec.get("effects") == ["create_version"])
    require(
        cmd[3].casefold() != cmd[5].casefold()
        and all(re.fullmatch(r"[\w][\w .-]{0,120}\.csv", n) for n in (cmd[3], cmd[5]))
    )
    return [cmd[3]]


def stage(root: Path, files: dict[str, bytes]):
    root.mkdir(exist_ok=True)
    for name, data in files.items():
        require(not Path(name).is_absolute() and ".." not in Path(name).parts)
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)
        path.chmod(0o444)
    root.chmod(0o755)


def rows(data: bytes):
    require(0 < len(data) <= LIMIT and b"\0" not in data)
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig")), strict=True))


def verify(source: bytes, result: bytes):
    original = [r for r in rows(source) if r]
    require(
        original and all(len(r) == len(original[0]) for r in original) and rows(result) == original
    )


async def require_engine(engine: str) -> None:
    require(
        re.fullmatch(r"sha256:[a-f0-9]{64}", engine)
        and await asyncio.to_thread(document_images.local_image_available, engine),
        "engine_unavailable",
    )


async def container(
    engine: str, root: Path, argv: list[str], *, launcher: str | None = None
) -> bytes:
    await require_engine(engine)
    name = "moldy-skill-" + uuid4().hex
    proc = await asyncio.create_subprocess_exec(
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--name",
        name,
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16m",
        "--user=1001:1001",
        "--pids-limit=32",
        "--memory=256m",
        "--cpus=1",
        "-v",
        f"{root}:/job:ro",
        "-w",
        "/job/package",
        "--entrypoint",
        "python3",
        engine,
        "-B",
        "-c",
        launcher or _LAUNCH,
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(45):
            if not proc.stdout:
                raise OSError("missing sandbox output")
            data = bytearray()
            while chunk := await proc.stdout.read(65536):
                data.extend(chunk)
                require(len(data) <= LIMIT)
            require(await proc.wait() == 0)
            return bytes(data)
    finally:
        if proc.returncode is None:
            remove = await asyncio.create_subprocess_exec(
                "docker",
                "rm",
                "-f",
                name,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await remove.wait()
            await proc.wait()


_LAUNCH = """
import subprocess,sys,os,stat
from pathlib import Path
out=Path('/tmp/out')
out.mkdir()
subprocess.run([sys.executable,'-B',*sys.argv[1:]],check=True,stdout=subprocess.DEVNULL)
if len(sys.argv)>2:
    file=Path(sys.argv[-1])
    if list(out.iterdir())!=[file] or not stat.S_ISREG(file.lstat().st_mode):
        sys.exit(1)
    sys.stdout.buffer.write(file.open('rb').read(1048577))
"""


async def run(fence, target, root: Path):
    from app.skills.execution.skill_dispatch import recheck

    cmd = target.argv
    with TemporaryDirectory() as folder:
        stage(Path(folder) / "package", target.files)
        await asyncio.to_thread(Path(folder).chmod, 0o755)
        argv = [cmd[1]]
        if len(cmd) > 2:
            async with open_run_session(fence) as db:
                refs, raw = await sources.read_inputs(
                    db, fence.tenant, fence.conversation_id, {cmd[3]}, lock=False
                )
                require(refs[cmd[3]].sha256 == target.evidence["files"][0][2])
            source = raw[cmd[3]]
            rows(source)
            stage(Path(folder) / "inputs", {cmd[3]: source})
            argv += ["--input", "/job/inputs/" + cmd[3], "--output", "/tmp/out/" + cmd[5]]  # noqa: S108
        await recheck()
        data = await container(target.evidence["runner"][2], Path(folder), argv)
    if len(cmd) == 2:
        return ""
    verify(source, data)
    await recheck()
    with (root / cmd[5]).open("xb") as stream:
        stream.write(data)
    return cmd[5]
