"""Run a pinned document worker via a private socket or the development Docker CLI."""

import asyncio
import base64
import json
import re
import shutil
import uuid
from pathlib import Path

from fastapi import HTTPException

from app.config import settings
from app.schemas.document_editing import MAX_EDIT_BYTES
from app.services.document_images import local_image_available

LIMIT = asyncio.Semaphore(2)
PRINT_LIMIT = asyncio.Semaphore(1)
DOCKER_START_FAILURES = (125, 126, 127)


def image(target: str) -> str:
    if target == "diagram":
        return settings.document_diagram_image
    if target == "studio":
        return settings.document_studio_image
    if target == "print":
        return settings.document_print_image
    return (
        settings.document_hangul_image
        if target in {"hwpx", "hwp", "pdf"}
        else settings.document_engine_image
    )


def enabled(target: str = "docx") -> bool:
    if target in {"studio", "diagram"} and (
        settings.document_engine_socket_dir or settings.app_env != "dev"
    ):
        return False
    return bool(
        settings.document_editor_enabled
        and settings.artifact_revisions
        and re.fullmatch(r"sha256:[0-9a-f]{64}", image(target))
        and (
            settings.document_engine_socket_dir
            or (settings.app_env == "dev" and shutil.which("docker"))
        )
    )


async def available(target: str) -> bool:
    if not enabled(target):
        return False
    pin = image(target)
    directory = settings.document_engine_socket_dir
    if not directory:
        return await asyncio.to_thread(local_image_available, pin)
    try:
        async with asyncio.timeout(1):
            reader, writer = await asyncio.open_unix_connection(_socket_path(directory, target))
            try:
                return await reader.readexactly(71) == pin.encode()
            finally:
                writer.close()
    except (OSError, asyncio.IncompleteReadError):
        return False


def _socket_path(directory: str, target: str) -> Path:
    kind = (
        "print" if target == "print" else "hangul" if target in {"hwpx", "hwp", "pdf"} else "office"
    )
    return Path(directory) / kind / "engine.sock"


async def _from_service(directory: str, target: str, pinned: str, payload: bytes) -> bytes:
    path = _socket_path(directory, target)
    if len(payload) > 32 * 1024**2:
        raise HTTPException(413, "DOCUMENT_TOO_LARGE")
    try:
        async with asyncio.timeout(75):
            try:
                reader, writer = await asyncio.open_unix_connection(path)
            except OSError:
                raise HTTPException(503, "DOCUMENT_ENGINE_UNAVAILABLE") from None
            try:
                identity = await reader.readexactly(71)
                if identity != pinned.encode() or image(target) != pinned or not enabled(target):
                    raise HTTPException(503, "DOCUMENT_ENGINE_CHANGED")
                writer.write(len(payload).to_bytes(4, "big"))
                writer.write(payload)
                await writer.drain()
                code = (await reader.readexactly(1))[0]
                if code == 20:
                    raise HTTPException(503, "DOCUMENT_RENDERER_UNAVAILABLE")
                if code == 2:
                    raise HTTPException(503, "DOCUMENT_ENGINE_INTERRUPTED")
                if code == 3:
                    raise HTTPException(413, "DOCUMENT_TOO_LARGE")
                if code:
                    raise HTTPException(422, "DOCUMENT_ENGINE_FAILED")
                size = int.from_bytes(await reader.readexactly(4), "big")
                if not 0 < size <= MAX_EDIT_BYTES:
                    raise HTTPException(413, "DOCUMENT_TOO_LARGE")
                result = await reader.readexactly(size)
                if not enabled(target) or image(target) != pinned:
                    raise HTTPException(503, "DOCUMENT_ENGINE_CHANGED")
                return result
            finally:
                writer.close()
    except (TimeoutError, OSError, asyncio.IncompleteReadError):
        raise HTTPException(503, "DOCUMENT_ENGINE_INTERRUPTED") from None


async def _write_request(proc: asyncio.subprocess.Process, payload: bytes) -> None:
    if proc.returncode in DOCKER_START_FAILURES or not proc.stdin:
        raise HTTPException(503, "DOCUMENT_ENGINE_UNAVAILABLE")
    try:
        proc.stdin.write(payload)
        await proc.stdin.drain()
        proc.stdin.close()
    except RuntimeError as error:
        if not proc.stdin.is_closing():
            raise
        raise HTTPException(503, "DOCUMENT_ENGINE_INTERRUPTED") from error


async def run(
    action: str,
    source: str,
    target: str,
    data: bytes,
    *,
    changes: list[dict] | None = None,
    assets: dict[str, str] | None = None,
) -> bytes:
    if target == "diagram" and (source != "html" or action not in {"export", "check_export"}):
        raise ValueError("Unknown diagram operation")
    if target == "studio" and (
        source not in {"xlsx", "pptx", "hwpx"} or action not in {"reference", "author", "layout"}
    ):
        raise ValueError("Unknown studio operation")
    printing = action == "print"
    engine_key = source if target == "pdf" and action == "convert" else target
    if printing:
        engine_key = "print"
    if not enabled(engine_key):
        raise HTTPException(503, "DOCUMENT_ENGINE_UNAVAILABLE")
    pinned = image(engine_key)
    if len(data) > MAX_EDIT_BYTES:
        raise HTTPException(413, "DOCUMENT_TOO_LARGE")
    payload = json.dumps(
        {
            "action": "convert" if printing else action,
            "changes": changes,
            "assets": assets,
            "source": source,
            "target": target,
            "data": base64.b64encode(data).decode(),
        }
    ).encode()
    name = "moldy-document-" + uuid.uuid4().hex
    async with PRINT_LIMIT if printing else LIMIT:
        if not enabled(engine_key) or pinned != image(engine_key):
            raise HTTPException(503, "DOCUMENT_ENGINE_CHANGED")
        if settings.document_engine_socket_dir:
            return await _from_service(
                settings.document_engine_socket_dir, engine_key, pinned, payload
            )
        try:
            proc = await asyncio.create_subprocess_exec(
                "docker",
                "run",
                "-i",
                "--rm",
                "--pull=never",
                "--name",
                name,
                "--network=none",
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=256m"
                if engine_key in {"studio", "diagram"}
                else "--tmpfs=/tmp:rw,noexec,nosuid,size=112m"
                if printing
                else "--tmpfs=/tmp:rw,size=192m",
                "--memory=3600m" if printing else "--memory=1g",
                "--cpus=3" if printing else "--cpus=2",
                "--pids-limit=128",
                "--user=1001:1001",
                pinned,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            raise HTTPException(503, "DOCUMENT_ENGINE_UNAVAILABLE") from None
        try:
            async with asyncio.timeout(75):
                if not proc.stdout:
                    raise HTTPException(503, "DOCUMENT_ENGINE_UNAVAILABLE")
                await _write_request(proc, payload)
                result = bytearray()
                while chunk := await proc.stdout.read(65536):
                    result.extend(chunk)
                    if len(result) > MAX_EDIT_BYTES:
                        raise HTTPException(413, "DOCUMENT_TOO_LARGE")
                code = await proc.wait()
                if code == 20:
                    raise HTTPException(503, "DOCUMENT_RENDERER_UNAVAILABLE")
                if code in DOCKER_START_FAILURES:
                    raise HTTPException(503, "DOCUMENT_ENGINE_UNAVAILABLE")
                if code or not result:
                    raise HTTPException(422, "DOCUMENT_ENGINE_FAILED")
                if not enabled(engine_key) or pinned != image(engine_key):
                    raise HTTPException(503, "DOCUMENT_ENGINE_CHANGED")
                return bytes(result)
        except (TimeoutError, BrokenPipeError, ConnectionResetError):
            raise HTTPException(503, "DOCUMENT_ENGINE_INTERRUPTED") from None
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.communicate()
                cleaner = await asyncio.create_subprocess_exec(
                    "docker",
                    "rm",
                    "-f",
                    name,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await cleaner.wait()
