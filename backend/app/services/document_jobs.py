from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
import signal
import socket
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile

from sqlalchemy import select

from app.agent_runtime.attachment_contract import AttachmentFile
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.config import settings
from app.database import tenant_sessions
from app.models.conversation_run import ConversationRun
from app.services.document_cache import ParseCache, ParseKey, cache
from app.services.document_images import local_image_available
from app.storage.document_formats import DOCUMENT_MIMES, OCR_FAILURES, PdfPages
from app.storage.document_formats import enabled_formats as enabled_formats

MAX_WORKER_BYTES = 20 * 1024**2

ROOT = Path(__file__).resolve().parents[2] / "document-worker"
PYTHON = ROOT / ".venv/bin/python"
MAX_EXPANDED = 256 * 1024 * 1024
LIMIT = asyncio.Semaphore(2)
lookups = ParseCache()
"""Pictures and cells. Apart from ``cache``, so that they do not push out the texts."""
PARTS = {
    "docx": "word/document.xml",
    "pptx": "ppt/presentation.xml",
    "xlsx": "xl/workbook.xml",
    "hwpx": "Contents/content.hpf",
}


def worker_available() -> bool:
    if path := settings.document_worker_socket:
        try:
            with socket.socket(socket.AF_UNIX) as probe:
                probe.settimeout(0.2)
                probe.connect(path)
            return True
        except OSError:
            return False
    return (
        local_image_available(settings.document_worker_image)
        if settings.document_worker_image
        else (
            settings.app_env == "dev"
            and PYTHON.is_file()
            and (ROOT / "node_modules/kordoc/dist/index.js").is_file()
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
    if ext == "hml":
        aliases.update({"text/xml", "application/xml", "application/hwpml", "text/plain"})
    if base not in aliases:
        raise ValueError("invalid document")
    if ext == "hml":
        head = data[:4096].removeprefix(b"\xef\xbb\xbf").lstrip()
        if (
            not re.match(rb"<\?xml\b[^>]*\?>\s*<HWPML(?:\s|>)", head)
            or b"</HWPML>" not in data
            or b"<!DOCTYPE" in data
            or b"<!ENTITY" in data
        ):
            raise ValueError("invalid document")
        return expected
    if ext in {"xls", "ppt"}:
        streams = ("Workbook", "Book") if ext == "xls" else ("PowerPoint Document",)
        if (
            len(data) < 512
            or not data.startswith(bytes.fromhex("D0CF11E0A1B11AE1"))
            or not any((name + "\0").encode("utf-16le") in data for name in streams)
            or any(name.encode("utf-16le") in data for name in ("VBA", "EncryptedPackage"))
        ):
            raise ValueError("invalid document")
        return expected
    if ext == "hwp":
        if len(data) >= 512 and data.startswith(
            b"HWP Document File V3.00 \x1a\x01\x02\x03\x04\x05"
        ):
            return expected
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
            kinds = [kind for kind, part in PARTS.items() if part in archive.namelist()]
            if ext == "odt":
                if (
                    kinds
                    or "content.xml" not in names
                    or archive.getinfo("mimetype").file_size > 100
                    or archive.read("mimetype") != expected.encode()
                    or any(n.startswith(("basic/", "scripts/")) for n in names)
                ):
                    raise ValueError("invalid document")
                return expected
            if kinds != [ext]:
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


@lru_cache(maxsize=6)
def _model_digest(path: Path, stamp: int, size: int) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def ocr_available() -> bool:
    if not settings.document_ocr_enabled or not worker_available():
        return False
    if settings.document_worker_image or settings.document_worker_socket:
        return True
    try:
        pins = {
            name: digest
            for digest, name in (
                line.split() for line in (ROOT / "ocr.sha256").read_text().splitlines()
            )
        }
        for name in ("det.onnx", "rec_korean.onnx", "rec_korean.yml"):
            model = ROOT / "ocr-models/ppocr" / name
            stat = model.stat()
            if model.is_symlink() or _model_digest(
                model, stat.st_ctime_ns, stat.st_size
            ) != pins.get("/models/ppocr/" + name):
                return False
        return True
    except (OSError, ValueError):
        return False


def decode_pdf(text: str) -> tuple[dict[int, str], list[int], list[int]]:
    result = json.loads(text)
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("native"), dict)
        or not isinstance(result.get("scans"), list)
    ):
        raise ValueError("Invalid PDF result")
    native = {}
    for key, body in result["native"].items():
        if (
            not key.isdecimal()
            or not 1 <= int(key) <= 100000
            or not isinstance(body, str)
            or not body.strip()
        ):
            raise ValueError("Invalid PDF text")
        native[int(key)] = body
    pages = result["scans"]
    if (not pages and not native) or any(
        type(n) is not int or not 1 <= n <= 100000 or n in native for n in pages
    ):
        raise ValueError("Invalid PDF pages")
    mixed = result.get("mixed", [])
    if not isinstance(mixed, list) or any(type(n) is not int or n not in native for n in mixed):
        raise ValueError("Invalid mixed pages")
    return native, pages, mixed


def scan_pages(data: bytes) -> list[int]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages = []
    readable = False
    for i, page in enumerate(reader.pages, 1):
        if (page.extract_text() or "").strip():
            readable = True
            continue
        resources = page.get("/Resources")
        objects = resources.get_object().get("/XObject") if resources else None
        if objects and any(
            obj.get_object().get("/Subtype") == "/Image" for obj in objects.get_object().values()
        ):
            pages.append(i)
    if not readable and not pages:
        raise ValueError("Empty PDF")
    return pages


OCR_PAGE_LIMIT = 8


class OcrUnavailableError(ValueError):
    pass


async def parse_document(
    data: bytes, suffix: str, pages: list[int] | None = None
) -> tuple[str, int]:
    if suffix == ".image":
        if pages or not await asyncio.to_thread(ocr_available):
            raise OcrUnavailableError
    elif suffix in {".preview", ".figure"}:
        valid_lengths = (1, 2) if suffix == ".figure" else (1,)
        if (
            not pages
            or len(pages) not in valid_lengths
            or not await asyncio.to_thread(worker_available)
        ):
            raise ValueError("Page rendering unavailable")
    elif suffix == ".pdf":
        if not await asyncio.to_thread(worker_available):
            raise ValueError("PDF worker unavailable")
        if pages and (len(pages) > OCR_PAGE_LIMIT or not await asyncio.to_thread(ocr_available)):
            raise OcrUnavailableError
    elif suffix.lstrip(".") not in DOCUMENT_MIMES or not await asyncio.to_thread(worker_available):
        raise ValueError("worker unavailable")
    if suffix.lstrip(".") in DOCUMENT_MIMES and await asyncio.to_thread(ocr_available):
        suffix += "+ocr"
    if path := settings.document_worker_socket:
        async with LIMIT, asyncio.timeout(70):
            code, stdout = await _socket_parse(path, data, suffix, pages or [])
        return _decode_result(suffix, code, stdout)
    command = [str(PYTHON), "-I", str(ROOT / "parse.py"), suffix]
    container_name = None
    if settings.document_worker_image:
        container_name = "moldy-doc-" + uuid.uuid4().hex
        command = [
            "docker",
            "run",
            "--pull=never",
            "--rm",
            "--name",
            container_name,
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
        env["KORDOC_MODEL_CACHE"] = str(ROOT / "ocr-models")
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
                if container_name:
                    cleanup = await asyncio.create_subprocess_exec(
                        "docker",
                        "rm",
                        "-f",
                        container_name,
                        env=env,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    try:
                        await asyncio.wait_for(cleanup.wait(), timeout=5)
                    except TimeoutError:
                        with suppress(ProcessLookupError):
                            cleanup.kill()
                        await cleanup.wait()
    return _decode_result(suffix, proc.returncode, stdout)


async def _socket_parse(path: str, data: bytes, suffix: str, pages: list[int]) -> tuple[int, bytes]:
    reader, writer = await asyncio.open_unix_connection(path, limit=1024)
    try:
        header = {"suffix": suffix, "pages": pages, "size": len(data)}
        writer.write(json.dumps(header).encode() + b"\n")
        writer.write(data)
        await writer.drain()
        status = await reader.readline()
        if not status:
            raise OSError("Document worker disconnected")
        output = bytearray()
        while chunk := await reader.read(65536):
            if len(output) + len(chunk) > 32 * 1024**2:
                raise ValueError("Document response too large")
            output.extend(chunk)
        return int(status), bytes(output)
    finally:
        writer.close()
        with suppress(ConnectionError):
            await writer.wait_closed()


def _decode_result(suffix: str, code: int | None, stdout: bytes) -> tuple[str, int]:
    if suffix in {".pdf", ".image"} and code == 78:
        raise OcrUnavailableError
    if code in (-9, 137, 143):
        raise OSError("Document worker stopped")
    if code or not stdout:
        raise ValueError("document parsing failed")
    result = json.loads(stdout)
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("text"), str)
        or type(result.get("warnings")) is not int
        or not result["text"].strip()
    ):
        raise ValueError("empty document")
    text = ExtractedText(result["text"])
    text.ocr = review_locations(result.get("ocr", []))
    return text, result["warnings"]


def review_locations(items: object) -> list[dict[str, int]]:
    if not isinstance(items, list):
        return []
    fields = ("page", "figure", "row", "confidence", "x", "y", "w", "h")
    approved = []
    for box in items[:24]:
        if not isinstance(box, dict) or not all(type(box.get(k)) is int for k in fields):
            continue
        if (
            1 <= box["page"] <= 100000
            and 0 <= box["figure"] <= 8
            and 1 <= box["row"] <= 100000
            and all(0 <= box[k] <= 100 for k in fields[3:])
        ):
            approved.append({k: box[k] for k in fields})
    return approved


async def render_document_figure(file: AttachmentFile, number: int, region: int = 0) -> str:
    ext = Path(file.filename).suffix.lower().lstrip(".")
    if not file.digest or not 1 <= number <= 8 or enabled_formats().get(ext) != file.mime_type:
        raise ValueError("Unavailable figure")
    data = await asyncio.to_thread(file.path.read_bytes)
    if len(data) > MAX_WORKER_BYTES or hashlib.sha256(data).hexdigest() != file.digest:
        raise ValueError("Document changed")
    await asyncio.to_thread(document_mime, file.filename, file.mime_type, data)
    image, _ = await parse_document(data, ".figure", [number, region] if region else [number])
    return image


async def render_pdf_page(data: bytes, page: int) -> str:
    image, _ = await parse_document(data, ".preview", [page])
    return image


@dataclass(frozen=True)
class DocumentLease:
    worker: str
    attempt: int
    generation: int


class DocumentLeaseLost(asyncio.CancelledError):
    """The owning chat or document attempt is no longer current."""


class ExtractedText(str):
    partial: bool = False
    ocr: list[dict[str, int]]


class ScanResults(dict[int, str]):
    ocr: list[dict[str, int]]


class DocumentJobs:
    def __init__(self, context: OrgContext, conversation_id: uuid.UUID, run_id: uuid.UUID):
        self.context = context
        self.conversation_id = conversation_id
        self.run_id = run_id

    async def hold(
        self, keys: list[str], choices: dict[str, str], missing: dict[str, list[int]] | None = None
    ) -> None:
        await self._persist([], keys, choices, missing)

    async def receipt(self, items: list[dict]) -> None:
        """An entry without ``ref`` only marks an answer that has no source."""
        await self._persist(items, [], {})

    async def _persist(
        self,
        items: list[dict],
        keys: list[str],
        choices: dict[str, str],
        missing: dict[str, list[int]] | None = None,
    ) -> None:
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
            meta = run.metadata_json or {}
            if keys:
                jobs = dict(meta.get("document_jobs", {}))
                held = {}
                for key in keys:
                    prior = jobs.get(key, {})
                    job = {
                        "status": "ready" if key in choices else "failed",
                        "attempt": 1,
                        "warnings": 0,
                        "ref_key": key,
                        **prior,
                        "job_id": str(uuid.uuid5(run.id, key)),
                        "revision": prior.get("revision", 0) + 1,
                        "retryable": True,
                    }
                    job["missing_pages"] = (missing or {}).get(key, [])
                    if key not in choices and job["status"] in {"ready", "ocr_ready"}:
                        job["status"] = "failed"
                    jobs[key] = job
                    held[key] = {
                        "job_id": job["job_id"],
                        "revision": job["revision"],
                        "block": choices.get(key),
                    }
                run.metadata_json = {**meta, "document_hold": held, "document_jobs": jobs}
                await db.commit()
                return
            snapshots = dict(meta.get("document_answers", {}))
            sources = [item for item in items if "ref" in item]
            unverified = [
                ident for ident in meta.get("document_unverified", []) if ident != str(run.id)
            ]
            answered = [str(run.id)]
            if items and (response_id := items[0].get("response_id")):
                from app.agent_runtime.message_utils import parse_msg_id

                key_id = str(parse_msg_id(response_id, self.conversation_id, 0))
                snapshots[key_id] = sources[:100]
                answered.insert(0, key_id)
            if items and not sources:
                unverified += answered
            previous = [dict(item) for item in meta.get("document_evidence", [])]
            for item in previous:
                item.pop("unverified_citation", None)
                item.pop("cited", None)
            unique = {}
            for item in [*sources, *previous]:
                key = (item["ref"]["id"], item.get("page"), item.get("selection"))
                if key not in unique or (
                    unique[key].get("omitted_reason") and not item.get("omitted_reason")
                ):
                    unique[key] = item
            run.metadata_json = {
                **(run.metadata_json or {}),
                "document_evidence": list(unique.values())[:100],
                "document_answers": dict(list(snapshots.items())[-32:]),
                "document_unverified": unverified[-32:],
            }
            await db.commit()

    async def record(
        self,
        key: str,
        status: str,
        warning_count: int = 0,
        *,
        lease: DocumentLease | None = None,
    ) -> DocumentLease | None:
        claiming = status in {"parsing", "ocr"} and not lease
        async with tenant_sessions(self.context)() as db:
            run = await db.scalar(
                select(ConversationRun)
                .where(
                    ConversationRun.id == self.run_id,
                    ConversationRun.conversation_id == self.conversation_id,
                    private_run_predicate(self.context),
                )
                .with_for_update(skip_locked=claiming)
            )
            if run is None and claiming:
                return None
            if run is None or (run.cancel_requested_at and status != "canceled"):
                raise DocumentLeaseLost
            meta = run.metadata_json or {}
            jobs = dict(meta.get("document_jobs", {}))
            prev = jobs.get(key, {})
            now = time.time()
            attempt = prev.get("attempt", 0)
            live = (
                prev.get("lease_until", 0) > now and prev.get("generation") == run.owner_generation
            )
            if lease:
                if not live or (prev.get("worker"), attempt, run.owner_generation) != (
                    lease.worker,
                    lease.attempt,
                    lease.generation,
                ):
                    raise DocumentLeaseLost
            elif live:
                if claiming:
                    return None
                raise DocumentLeaseLost
            if claiming:
                if prev.get("status") != "queued":
                    raise DocumentLeaseLost
                attempt += 1
                lease = DocumentLease(uuid.uuid4().hex, attempt, run.owner_generation)
            jobs[key] = {
                "job_id": str(uuid.uuid5(self.run_id, key)),
                "ref_key": key,
                "status": status,
                "revision": prev.get("revision", 0) + 1,
                "warnings": warning_count,
                "retryable": status == "failed",
                "attempt": attempt,
            }
            if lease and status in {"parsing", "ocr"}:
                jobs[key].update(
                    worker=lease.worker, generation=lease.generation, lease_until=now + 60
                )
            run.metadata_json = {**meta, "document_jobs": jobs}
            await db.commit()
            return lease

    async def consume(
        self, key: str, data: bytes, suffix: str, pages: list[int] | None = None
    ) -> tuple[str, int]:
        status = "ocr" if pages else "parsing"
        selected = pages[:OCR_PAGE_LIMIT] if pages else None
        for retry in range(2):
            await self.record(key, "queued")
            lease = None
            for _ in range(40):
                lease = await self.record(key, status)
                if lease:
                    break
                await asyncio.sleep(0.1)
            if not lease:
                raise DocumentLeaseLost
            scope = ParseKey(
                self.context,
                key,
                hashlib.sha256(data).hexdigest(),
                suffix,
                tuple(selected or []),
                (settings.document_worker_socket or settings.document_worker_image or "dev")
                + (
                    "+ocr"
                    if suffix.lstrip(".") in DOCUMENT_MIMES
                    and await asyncio.to_thread(ocr_available)
                    else ""
                ),
            )
            task = asyncio.create_task(
                cache.read(scope, lambda: parse_document(data, suffix, selected))
            )
            try:
                while not (await asyncio.wait({task}, timeout=15))[0]:
                    await self.record(key, status, lease=lease)
                text, warnings = task.result()
                if suffix == ".pdf" and not pages:
                    decode_pdf(text)
                if pages:
                    values = json.loads(text)
                    warnings = sum(not (values.get(str(page)) or "").strip() for page in pages)
                    if warnings == len(pages):
                        raise ValueError("Empty OCR result")
                    result = "ocr_partial" if warnings else "ocr_ready"
                else:
                    result = "partial" if warnings else "ready"
                await self.record(key, result, warnings, lease=lease)
                return text, warnings
            except OcrUnavailableError:
                await self.record(key, "ocr_unavailable", len(pages or []), lease=lease)
                raise
            except asyncio.CancelledError:
                with suppress(DocumentLeaseLost):
                    await self.record(key, "canceled", lease=lease)
                raise
            except (OSError, ValueError, TimeoutError) as error:
                await self.record(key, "failed", lease=lease)
                if retry or isinstance(error, ValueError):
                    raise
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        raise ValueError("Document worker exhausted retries")

    async def render(self, data: bytes, page: int) -> str:
        digest = (await asyncio.to_thread(hashlib.sha256, data)).hexdigest()
        return await self._recent(digest, f"page {page}", lambda: render_pdf_page(data, page))

    async def figure(self, file: AttachmentFile, number: int, region: int = 0) -> str:
        return await self._recent(
            file.digest,
            f"figure {number} {region}",
            lambda: render_document_figure(file, number, region),
        )

    async def sheet(self, file: AttachmentFile, sheet: str, address: str) -> str:
        from app.agent_runtime.document_tools import sheet_cells

        return await self._recent(
            file.digest, f"{address} {sheet}", lambda: sheet_cells(file, sheet, address)
        )

    async def _recent(
        self, digest: str | None, part: str, look: Callable[[], Awaitable[str]]
    ) -> str:
        """What this person just looked up is not read or drawn again."""
        if not digest:
            return await look()

        async def fresh() -> tuple[str, int]:
            return await look(), 0

        found, _ = await lookups.read(ParseKey(self.context, part, digest, "", (), ""), fresh)
        return found

    async def image_text(self, file: AttachmentFile) -> str:
        if not file.digest or not await asyncio.to_thread(ocr_available):
            return ""
        data = await asyncio.to_thread(file.path.read_bytes)
        if len(data) > MAX_WORKER_BYTES or hashlib.sha256(data).hexdigest() != file.digest:
            raise ValueError("Image changed")
        text, _ = await self.consume(file.id, data, ".image")
        return text

    async def recognize(
        self, key: str, path: Path, digest: str | None, requested: int | None = None
    ) -> dict[int, str]:
        data = await asyncio.to_thread(path.read_bytes)
        if not digest or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Document changed")
        if not (
            settings.document_worker_socket
            or settings.document_worker_image
            or await asyncio.to_thread(worker_available)
        ):
            try:
                pages = await asyncio.to_thread(scan_pages, data)
            except Exception:
                await self.record(key, "failed")
                return {}
            await self.record(key, "ocr_unavailable" if pages else "ready", len(pages))
            return dict.fromkeys(pages, "OCR unavailable")
        try:
            text, _ = await self.consume(key, data, ".pdf")
            native, pages, mixed = decode_pdf(text)
        except (ValueError, OSError, TimeoutError):
            return PdfPages({}, {})
        if mixed and await asyncio.to_thread(ocr_available):
            pages.extend(mixed)
        if not pages:
            return PdfPages(native, {})
        scans = await self._ocr(key, data, pages, requested)
        for page in mixed:
            if scans.get(page) in OCR_FAILURES:
                continue
            extra = scans.pop(page, "")
            if extra and extra != native[page]:
                original = native[page]
                if original in extra:
                    extra = extra.replace(original, "", 1).strip()
                if extra:
                    native[page] += "\n[OCR · verify figures against original]\n" + extra
        combined = PdfPages(native, scans)
        combined.ocr = getattr(scans, "ocr", [])
        return combined

    async def _ocr(
        self, key: str, data: bytes, pages: list[int], requested: int | None
    ) -> dict[int, str]:
        if requested is not None and requested in pages:
            pages = [requested, *(number for number in pages if number != requested)]
        if not await asyncio.to_thread(ocr_available):
            await self.record(key, "ocr_unavailable", len(pages))
            return dict.fromkeys(pages, "OCR unavailable")
        try:
            text, _ = await self.consume(key, data, ".pdf", pages)
            values = json.loads(text)
            scans = ScanResults(
                {
                    page: ((values.get(str(page)) or "").strip() or "OCR empty")
                    if page in pages[:OCR_PAGE_LIMIT]
                    else "OCR limit reached"
                    for page in pages
                }
            )
            scans.ocr = getattr(text, "ocr", [])
            return scans
        except OcrUnavailableError:
            return dict.fromkeys(pages, "OCR unavailable")
        except (ValueError, OSError, TimeoutError):
            return {
                page: "OCR failed" if index < OCR_PAGE_LIMIT else "OCR limit reached"
                for index, page in enumerate(pages)
            }

    async def read(self, key: str, path: Path, filename: str, mime: str, digest: str | None) -> str:
        try:
            data = await asyncio.to_thread(path.read_bytes)
            if digest and hashlib.sha256(data).hexdigest() != digest:
                raise ValueError
            if Path(filename).suffix.lower().lstrip(".") not in enabled_formats():
                raise ValueError("Document format disabled")
            await asyncio.to_thread(document_mime, filename, mime, data)
        except (OSError, ValueError, TimeoutError):
            await self.record(key, "failed")
            raise
        text, warnings = await self.consume(key, data, Path(filename).suffix.lower())
        result = ExtractedText(text)
        result.partial = bool(warnings)
        result.ocr = getattr(text, "ocr", [])
        return result
