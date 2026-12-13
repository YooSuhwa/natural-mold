from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import shutil
import signal
import uuid
from contextlib import suppress
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile

from sqlalchemy import select

from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.config import settings
from app.database import tenant_sessions
from app.models.conversation_run import ConversationRun
from app.services.artifact_paths import DOCUMENT_MIMES

ROOT = Path(__file__).resolve().parents[2] / "document-worker"
PYTHON = ROOT / ".venv/bin/python"
MAX_EXPANDED = 256 * 1024 * 1024
LIMIT = asyncio.Semaphore(2)
PARTS = {
    "docx": "word/document.xml",
    "pptx": "ppt/presentation.xml",
    "xlsx": "xl/workbook.xml",
    "hwpx": "Contents/content.hpf",
}


def worker_available() -> bool:
    return (
        bool(shutil.which("docker"))
        if settings.document_worker_image
        else (
            settings.app_env == "dev"
            and PYTHON.is_file()
            and (ROOT / "node_modules/kordoc/dist/cli.js").is_file()
        )
    )


def document_mime(filename: str, mime: str, data: bytes) -> str:
    ext = Path(filename).suffix.lower().lstrip(".")
    expected = DOCUMENT_MIMES.get(ext)
    base = mime.split(";")[0].strip().lower()
    if not expected:
        if base in DOCUMENT_MIMES.values() or ext in {"docm", "xlsm", "pptm"}:
            raise ValueError("invalid document")
        return mime
    aliases = {"application/octet-stream", "application/zip", "", expected}
    if ext in {"hwp", "hwpx"}:
        aliases.update(
            {f"application/{ext}", f"application/vnd.hancom.{ext}", f"application/haansoft{ext}"}
        )
    if base not in aliases:
        raise ValueError("invalid document")
    if ext == "hwp":
        if (
            not data.startswith(bytes.fromhex("D0CF11E0A1B11AE1"))
            or "FileHeader".encode("utf-16le") not in data
            or b"HWP Document File" not in data
        ):
            raise ValueError("invalid document")
        return expected
    if not data.startswith(b"PK\x03\x04"):
        raise ValueError("invalid document")
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if len(infos) > 5000 or sum(i.file_size for i in infos) > MAX_EXPANDED:
                raise ValueError("invalid document")
            names = set()
            for info in infos:
                name = info.filename
                path = PurePosixPath(name)
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or "\\" in name
                    or ":" in name
                    or info.flag_bits & 1
                    or info.external_attr >> 28 == 10
                    or name.lower() in names
                    or name.lower().endswith(("vbaproject.bin", ".zip", ".docm", ".xlsm", ".pptm"))
                ):
                    raise ValueError("invalid document")
                names.add(name.lower())
            if [kind for kind, part in PARTS.items() if part in archive.namelist()] != [ext]:
                raise ValueError("invalid document")
            if ext != "hwpx":
                if archive.getinfo("[Content_Types].xml").file_size > 2**20:
                    raise ValueError("invalid document")
                types = archive.read("[Content_Types].xml").lower()
                if b"vbaproject" in types or any(
                    b"macroenabled" in entry
                    and (b"override" in entry or any(name.endswith(".bin") for name in names))
                    for entry in types.split(b"<")
                ):
                    raise ValueError("invalid document")
    except (BadZipFile, KeyError, RuntimeError, NotImplementedError, OSError) as exc:
        raise ValueError("invalid document") from exc
    return expected


def ocr_available() -> bool:
    if not worker_available():
        return False
    if settings.document_worker_image:
        return settings.document_ocr_enabled
    return bool(
        shutil.which("pdftoppm")
        and shutil.which("tesseract")
        and all((ROOT / f".venv/models/{lang}.traineddata").is_file() for lang in ("kor", "eng"))
    )


def scan_pages(data: bytes) -> list[int]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages = []
    for i, page in enumerate(reader.pages, 1):
        if i > 100:
            break
        if (page.extract_text() or "").strip():
            continue
        resources = page.get("/Resources")
        objects = resources.get_object().get("/XObject") if resources else None
        if objects and any(
            obj.get_object().get("/Subtype") == "/Image" for obj in objects.get_object().values()
        ):
            pages.append(i)
    return pages


async def parse_document(
    data: bytes, suffix: str, pages: list[int] | None = None
) -> tuple[str, int]:
    if suffix == ".preview":
        if (
            not pages
            or len(pages) != 1
            or not await asyncio.to_thread(worker_available)
            or (not settings.document_worker_image and not shutil.which("pdftoppm"))
        ):
            raise ValueError("Page rendering unavailable")
    elif suffix == ".pdf":
        if not pages or len(pages) > 8 or not await asyncio.to_thread(ocr_available):
            raise ValueError("OCR unavailable")
    elif suffix.lstrip(".") not in DOCUMENT_MIMES or not await asyncio.to_thread(worker_available):
        raise ValueError("worker unavailable")
    command = [str(PYTHON), "-I", str(ROOT / "parse.py"), suffix]
    if settings.document_worker_image:
        command = [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network=none",
            "--read-only",
            "--memory=1g",
            "--pids-limit=64",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--tmpfs=/tmp:rw,noexec,nosuid,size=256m",
            settings.document_worker_image,
            suffix,
        ]
    env = {"PATH": os.environ["PATH"], "KORDOC_OFFLINE": "1"}
    if pages:
        command.extend(map(str, pages))
        if not settings.document_worker_image:
            env["TESSDATA_PREFIX"] = str(ROOT / ".venv/models")
            env["OMP_THREAD_LIMIT"] = "1"
    async with LIMIT:
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
            env=env,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(data), timeout=60)
        finally:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                await proc.wait()
    if proc.returncode or not stdout:
        raise ValueError("document parsing failed")
    result = json.loads(stdout)
    if not result["text"].strip():
        raise ValueError("empty document")
    return result["text"], result["warnings"]


class DocumentJobs:
    def __init__(self, context: OrgContext, conversation_id: uuid.UUID, run_id: uuid.UUID):
        self.context = context
        self.conversation_id = conversation_id
        self.run_id = run_id

    async def receipt(self, items: list[dict]) -> None:
        async with tenant_sessions(self.context)() as db:
            run = await db.scalar(
                select(ConversationRun)
                .where(
                    ConversationRun.id == self.run_id,
                    ConversationRun.conversation_id == self.conversation_id,
                    private_run_predicate(self.context),
                )
                .with_for_update()
            )
            if run is None or run.cancel_requested_at:
                return
            previous = (run.metadata_json or {}).get("document_evidence", [])
            unique = {}
            for item in [*previous, *items]:
                unique[(item["ref"]["id"], item.get("page"), item.get("selection"))] = item
            run.metadata_json = {
                **(run.metadata_json or {}),
                "document_evidence": list(unique.values())[-100:],
            }
            await db.commit()

    async def record(self, key: str, status: str, warning_count: int = 0) -> None:
        async with tenant_sessions(self.context)() as db:
            run = await db.scalar(
                select(ConversationRun)
                .where(
                    ConversationRun.id == self.run_id,
                    ConversationRun.conversation_id == self.conversation_id,
                    private_run_predicate(self.context),
                )
                .with_for_update()
            )
            if run is None or run.cancel_requested_at and status != "canceled":
                raise asyncio.CancelledError
            meta = run.metadata_json or {}
            jobs = dict(meta.get("document_jobs", {}))
            jobs[key] = {
                "job_id": str(uuid.uuid5(self.run_id, key)),
                "ref_key": key,
                "status": status,
                "revision": jobs.get(key, {}).get("revision", 0) + 1,
                "warnings": warning_count,
                "retryable": status == "failed",
            }
            run.metadata_json = {**meta, "document_jobs": jobs}
            await db.commit()

    async def recognize(self, key: str, path: Path, digest: str | None) -> dict[int, str]:
        data = await asyncio.to_thread(path.read_bytes)
        if not digest or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Document changed")
        try:
            pages = await asyncio.to_thread(scan_pages, data)
        except Exception:
            return {}
        if not pages:
            return {}
        if not await asyncio.to_thread(ocr_available):
            await self.record(key, "ocr_unavailable", len(pages))
            return dict.fromkeys(pages, "OCR unavailable")
        await self.record(key, "ocr")
        try:
            text, _ = await parse_document(data, ".pdf", pages[:8])
            values = json.loads(text)
            results = {
                page: (values.get(str(page)) or "OCR empty")
                if page in pages[:8]
                else "OCR limit reached"
                for page in pages
            }
            count = sum(not values.get(str(page)) for page in pages)
            await self.record(key, "ocr_partial" if count else "ocr_ready", count)
            return results
        except asyncio.CancelledError:
            await self.record(key, "canceled")
            raise
        except (ValueError, OSError, TimeoutError):
            await self.record(key, "failed")
            return dict.fromkeys(pages, "OCR failed")

    async def read(self, key: str, path: Path, filename: str, mime: str, digest: str | None) -> str:
        await self.record(key, "parsing")
        try:
            data = await asyncio.to_thread(path.read_bytes)
            if digest and hashlib.sha256(data).hexdigest() != digest:
                raise ValueError
            await asyncio.to_thread(document_mime, filename, mime, data)
            text, warnings = await parse_document(data, Path(filename).suffix.lower())
            await self.record(key, "partial" if warnings else "ready", warnings)
            return text
        except asyncio.CancelledError:
            await self.record(key, "canceled")
            raise
        except (OSError, ValueError, TimeoutError):
            await self.record(key, "failed")
            raise
