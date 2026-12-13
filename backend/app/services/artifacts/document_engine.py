"""Bounded, one-shot development runner for pinned document engine images."""

import asyncio
import base64
import json
import re
import shutil
import uuid

from fastapi import HTTPException

from app.config import settings
from app.schemas.document_editing import MAX_EDIT_BYTES

LIMIT = asyncio.Semaphore(2)
PRINT_LIMIT = asyncio.Semaphore(1)


def image(target: str) -> str:
    if target == "print":
        return settings.document_print_image
    return (
        settings.document_hangul_image
        if target in {"hwpx", "hwp", "pdf"}
        else settings.document_engine_image
    )


def enabled(target: str = "docx") -> bool:
    return bool(
        settings.app_env == "dev"
        and settings.document_editor_enabled
        and settings.artifact_revisions
        and re.fullmatch(r"sha256:[0-9a-f]{64}", image(target))
        and shutil.which("docker")
    )


async def run(
    action: str,
    source: str,
    target: str,
    data: bytes,
    *,
    changes: list[dict] | None = None,
    assets: dict[str, str] | None = None,
) -> bytes:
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
                "--tmpfs=/tmp:rw,noexec,nosuid,size=112m"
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
                if not proc.stdin or not proc.stdout:
                    raise HTTPException(503, "DOCUMENT_ENGINE_UNAVAILABLE")
                proc.stdin.write(payload)
                await proc.stdin.drain()
                proc.stdin.close()
                result = bytearray()
                while chunk := await proc.stdout.read(65536):
                    result.extend(chunk)
                    if len(result) > MAX_EDIT_BYTES:
                        raise HTTPException(413, "DOCUMENT_TOO_LARGE")
                code = await proc.wait()
                if code == 20:
                    raise HTTPException(503, "DOCUMENT_RENDERER_UNAVAILABLE")
                if code in (125, 126, 127):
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
