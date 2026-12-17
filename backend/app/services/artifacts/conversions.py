"""Private, explicit format changes. Always publish a separate artifact."""

import asyncio
import base64
import csv
import io
import json
import re
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal

from defusedxml import ElementTree
from fastapi import HTTPException
from markdown_it import MarkdownIt
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.attachment_scope import load_private_attachment
from app.authz.org_context import OrgContext
from app.config import settings
from app.error_codes import file_not_found
from app.models.conversation_artifact import ArtifactProposal, ConversationArtifact
from app.models.document_editing import DocumentConversionCancellation, DocumentCopyRequest
from app.schemas.document_editing import MAX_EDIT_BYTES, Sha256
from app.services.artifacts import (
    csv_sheet,
    document_engine,
    document_output,
    document_resources,
    file_proposals,
    hangul,
    office_checks,
    proposals,
    report_layout,
    working_copies,
)
from app.services.document_jobs import DOCUMENT_MIMES, document_mime

MIMES = {**DOCUMENT_MIMES, "pdf": "application/pdf", "csv": "text/csv", "md": "text/markdown"}
ROUTES = {
    "docx": "hwpx",
    "md": "docx",
    "markdown": "docx",
    "hwp": "hwpx",
    "hwpx": "hwp",
    "xlsx": "csv",
    "pdf": "md",
}


PRINTABLE = ("docx", "xlsx", "pptx", "md", "markdown", "html")
SOURCES = tuple(dict.fromkeys((*ROUTES, *PRINTABLE)))


class Conversion(document_output.OutputRequest):
    source: Literal["attachment", "artifact"]
    source_id: uuid.UUID
    source_version_id: uuid.UUID | None = None
    source_sha256: Sha256
    target_format: Literal["docx", "hwpx", "hwp", "csv", "md", "pdf"]
    accept_layout_changes: Literal[True]
    sheet_name: str | None = Field(
        default=None, min_length=1, max_length=31, exclude_if=lambda v: v is None
    )


def enabled(ext: str) -> bool:
    if ext == "docx" and not (
        settings.document_hangul_import_enabled and document_engine.enabled("hwpx")
    ):
        return False
    return ext in ROUTES and document_engine.enabled(ext)


def targets(ext: str) -> list[str]:
    printing = (
        ext in PRINTABLE and document_engine.enabled("print") and document_engine.enabled("pdf")
    )
    if not enabled(ext):
        return ["pdf"] if printing else []
    formats = [ROUTES[ext]]
    if (
        ext in ("hwpx", "hwp")
        and settings.document_word_import_enabled
        and document_engine.enabled("docx")
    ):
        formats.append("docx")
    if ext in ("hwpx", "hwp") and settings.document_hangul_pdf_enabled:
        formats.append("pdf")
    if (
        ext in ("md", "markdown")
        and settings.document_hangul_import_enabled
        and document_engine.enabled("hwpx")
    ):
        formats.append("hwpx")
    if printing:
        formats.append("pdf")
    return formats


def engine_id(ext: str, target: str) -> str:
    if target == "pdf" and ext in PRINTABLE:
        return document_engine.image("print") + "+" + document_engine.image("pdf")
    if (ext in ("docx", "md", "markdown") and target == "hwpx") or (
        ext == "hwp" and target == "docx"
    ):
        return document_engine.image(ext) + "+" + document_engine.image(target)
    return document_engine.image("docx" if target == "docx" else ext)


def result_name(name: str, target: str, sheet_name: str | None = None) -> str:
    stem = Path(name.replace("\\", "/")).stem
    if (
        not stem.strip()
        or stem.startswith(".")
        or len(stem.encode()) > 232
        or any(ord(c) < 32 for c in stem)
    ):
        raise HTTPException(422, "INVALID_FILENAME")
    if sheet_name is not None:
        if (
            target != "csv"
            or len(sheet_name) > 31
            or not sheet_name.strip()
            or any(ch in '/\\:*?"<>|' or not ch.isprintable() for ch in sheet_name)
        ):
            raise HTTPException(422, "INVALID_FILENAME")
        suffix = " - " + sheet_name
        while len((stem + suffix).encode()) > 232:
            stem = stem[:-1]
        stem += suffix
    return stem + "." + target


def markdown(
    raw: bytes, resources: dict[str, str]
) -> tuple[bytes, dict[str, str], str, list[list[list[str]]]]:
    text = raw.decode("utf-8-sig")
    assets = {}
    words = []
    tables: list[list[list[str]]] = []
    in_cell = False
    for block in MarkdownIt().enable("table").parse(text):
        if block.type == "table_open":
            tables.append([])
        elif block.type == "tr_open":
            tables[-1].append([])
        elif block.type in {"td_open", "th_open"}:
            tables[-1][-1].append("")
            in_cell = True
        elif block.type in {"td_close", "th_close"}:
            in_cell = False
        if block.type not in {
            "heading_open",
            "heading_close",
            "paragraph_open",
            "paragraph_close",
            "inline",
            "bullet_list_open",
            "bullet_list_close",
            "list_item_open",
            "list_item_close",
            "ordered_list_open",
            "ordered_list_close",
            "table_open",
            "table_close",
            "thead_open",
            "thead_close",
            "tr_open",
            "tr_close",
            "th_open",
            "th_close",
            "tbody_open",
            "tbody_close",
            "td_open",
            "td_close",
        }:
            raise ValueError("Unsupported Markdown block")
        for token in block.children or []:
            if token.type == "image":
                path = token.attrGet("src")
                if (
                    not isinstance(path, str)
                    or path not in resources
                    or not re.fullmatch(r"[a-zA-Z0-9._/-]+", path)
                    or text.count("](" + path + ")") != 1
                ):
                    raise ValueError("Missing image")
                mime, _, encoded = resources[path].partition(",")
                suffix = {"data:image/png;base64": "png", "data:image/jpeg;base64": "jpg"}[mime]
                safe = f"asset{len(assets)}.{suffix}"
                assets[safe] = encoded
                text = text.replace("](" + path + ")", "](" + safe + ")")
            elif token.type in {"text", "code_inline"}:
                words.append(token.content)
                if in_cell:
                    tables[-1][-1][-1] += token.content
            elif token.type not in {
                "em_open",
                "em_close",
                "strong_open",
                "strong_close",
                "softbreak",
                "hardbreak",
            }:
                raise ValueError("Unsupported inline")
    if text.count("![") != len(assets) or not "".join(words).strip():
        raise ValueError("Unverified Markdown")
    return text.encode(), assets, "".join(words), tables


def check_word(result: bytes, assets: dict[str, str], expected: str, tables: list[list[list[str]]]):
    parts = office_checks.check_office(result, "docx")
    root = ElementTree.fromstring(parts["word/document.xml"])
    text = "".join(t.text or "" for t in root.findall(".//{*}t"))
    office_checks.check_word_tables(root, tables)
    if "".join(text.split()) != "".join(expected.split()):
        raise ValueError("Lost content")
    drawings = root.findall(".//{*}drawing")
    expected_images = [base64.b64decode(s, validate=True) for s in assets.values()]
    if (
        len(drawings) != len(expected_images)
        or [report_layout.word_image(node, parts) for node in drawings] != expected_images
        or sorted(b for k, b in parts.items() if k.startswith("word/media/"))
        != sorted(expected_images)
    ):
        raise ValueError("Image changed")


def export_csv(data: bytes, sheet_name: str | None = None) -> bytes:
    values = csv_sheet.values(data, sheet_name)
    rows = {}
    width = 0
    for address, value in values.items():
        match = re.fullmatch("([A-Z])([1-9][0-9]{0,2})", address)
        if not match or value.lstrip().startswith(("=", "+", "-", "@")):
            raise ValueError("Unsafe CSV")
        row, column = int(match[2]), ord(match[1]) - 64
        rows[row, column] = value
        width = max(width, column)
    if not any(v.strip() for v in values.values()):
        raise ValueError("Empty sheet")
    out = io.StringIO()
    writer = csv.writer(out)
    for i in range(1, max(rows)[0] + 1):
        writer.writerow([rows.get((i, j), "") for j in range(1, width + 1)])
    if len(out.getvalue().encode()) > 4 * 1024**2:
        raise ValueError("Large CSV")
    return out.getvalue().encode("utf-8-sig")


async def build(ext: str, data: bytes, resources: dict[str, str]) -> bytes:
    if not enabled(ext):
        raise HTTPException(503, "CONVERSION_UNAVAILABLE")
    if len(data) > 4 * 1024**2:
        raise HTTPException(413, "DOCUMENT_TOO_LARGE")
    try:
        if ext in ("md", "markdown"):
            source, assets, expected, tables = await asyncio.to_thread(markdown, data, resources)
            result = await document_engine.run("convert", "md", "docx", source, assets=assets)
            await asyncio.to_thread(check_word, result, assets, expected, tables)
            return result
        if ext == "docx":
            from app.services.artifacts.word_hangul import import_hangul

            return await import_hangul(data)
        if ext == "xlsx":
            return await asyncio.to_thread(export_csv, data)
        if ext == "pdf":
            if not data.startswith(b"%PDF-"):
                raise ValueError("Invalid PDF")
            fields = json.loads(await document_engine.run("extract", "pdf", "pdf", data))
            if not fields:
                raise HTTPException(422, "PDF_INCOMPLETE_TEXT")
            return ("\n".join("    " + line["value"] for line in fields) + "\n").encode()
        target = ROUTES[ext]
        await asyncio.to_thread(document_mime, "source." + ext, MIMES[ext], data)
        result = await document_engine.run("convert", ext, target, data)
        await asyncio.to_thread(document_mime, "result." + target, MIMES[target], result)
        if target == "hwpx":
            await asyncio.to_thread(hangul.section, result)
        return result
    except (ValueError, KeyError, IndexError, ElementTree.ParseError) as e:
        raise HTTPException(422, "CONVERSION_LOSS") from e


CONVERSION_SECONDS = 80


async def build_with_deadline(
    ext: str, data: bytes, resources: dict[str, str], target: str, sheet_name: str | None = None
) -> bytes:
    try:
        async with asyncio.timeout(CONVERSION_SECONDS):
            if target not in targets(ext):
                raise HTTPException(422, "UNSUPPORTED_CONVERSION")
            if sheet_name is not None:
                if ext != "xlsx" or target != "csv" or not 1 <= len(sheet_name) <= 31:
                    raise HTTPException(422, "UNSUPPORTED_CONVERSION")
                try:
                    return await asyncio.to_thread(export_csv, data, sheet_name)
                except ValueError as exc:
                    raise HTTPException(422, "CONVERSION_LOSS") from exc
            if target == "pdf" and ext in PRINTABLE:
                from app.services.artifacts import printed_documents

                return await printed_documents.export(ext, data, resources)
            if target == "pdf" and ext in ("hwpx", "hwp"):
                if len(data) > (MAX_EDIT_BYTES if ext == "hwpx" else 4 * 1024**2):
                    raise HTTPException(413, "DOCUMENT_TOO_LARGE")
                source = await build("hwp", data, {}) if ext == "hwp" else data
                from app.services.document_studio import hangul_layout

                try:
                    source = await asyncio.to_thread(hangul_layout.print_source, source)
                except ValueError as exc:
                    raise HTTPException(422, "CONVERSION_LOSS") from exc
                result = await document_engine.run("convert", "hwpx", "pdf", source)
                if not result.startswith(b"%PDF-") or not result.rstrip().endswith(b"%%EOF"):
                    raise HTTPException(422, "CONVERSION_LOSS")
                return result
            if ext in ("md", "markdown") and target == "hwpx":
                intermediate = await build(ext, data, resources)
                return await build("docx", intermediate, {})
            if ext in ("hwp", "hwpx") and target == "docx":
                from app.services.artifacts.hangul_word import import_word

                source = await build("hwp", data, {}) if ext == "hwp" else data
                return await import_word(source)
            return await build(ext, data, resources)
    except TimeoutError as error:
        raise HTTPException(503, "CONVERSION_TIMEOUT") from error


async def cancel(
    db: AsyncSession, context: OrgContext, body: document_output.OutputRequest
) -> bool:
    await proposals.destination(db, context, body.target_conversation_id, lock=True)
    key = (body.target_conversation_id, body.request_id)
    if await db.get(DocumentCopyRequest, key):
        return False
    if not await db.get(DocumentConversionCancellation, key):
        if not settings.document_editor_enabled or not settings.artifact_revisions:
            raise HTTPException(503, "DOCUMENT_EDITOR_DISABLED")
        db.add(DocumentConversionCancellation(target_id=key[0], request_id=key[1]))
        await db.commit()
    return True


async def convert(
    db: AsyncSession,
    context: OrgContext,
    body: Conversion,
    *,
    verify_run: Callable[[], Awaitable[uuid.UUID]] | None = None,
    authorize_publication: Callable[[], Awaitable[None]] | None = None,
):
    target = body.target_format
    metadata = {
        "source_kind": body.source,
        "source_id": str(body.source_id),
        "source_sha256": body.source_sha256,
        "source_version_id": str(body.source_version_id) if body.source_version_id else None,
        "target_format": target,
    }

    if body.sheet_name is not None:
        metadata["sheet_name"] = body.sheet_name

    async def load(lock: bool):
        images = {}
        if body.source == "attachment":
            upload = await load_private_attachment(db, body.source_id, context)
            if upload is None or body.source_version_id is not None:
                raise file_not_found()
            if lock:
                await db.refresh(upload, with_for_update=True)
                if not await load_private_attachment(db, body.source_id, context):
                    raise file_not_found()
            name = upload.filename
            data = await asyncio.to_thread(working_copies.read_upload, upload, body.source_sha256)
        else:
            item = await proposals.source(db, context, body.source_id, lock=lock)
            if not body.source_version_id:
                raise file_not_found()
            name = item.display_name
            data = await file_proposals.read_base(
                db, item, body.source_version_id, body.source_sha256
            )
            images = await document_resources.read_resources(
                db, context, item.id, body.source_version_id
            )
        ext = Path(name).suffix.lower()[1:]
        if target not in targets(ext):
            raise HTTPException(422, "UNSUPPORTED_CONVERSION")
        return name, ext, data, images

    await proposals.destination(db, context, body.target_conversation_id)

    async def ensure_active():
        if await db.get(
            DocumentConversionCancellation, (body.target_conversation_id, body.request_id)
        ):
            raise HTTPException(409, "CONVERSION_CANCELED")

    await ensure_active()
    original, ext, data, resources = await load(False)
    metadata["engine"] = engine_id(ext, target)

    async def check():
        chat_run_id = await verify_run() if verify_run else None
        await ensure_active()
        if await load(True) != (original, ext, data, resources) or metadata["engine"] != engine_id(
            ext, target
        ):
            raise HTTPException(409, "SOURCE_CHANGED")
        return chat_run_id

    return await document_output.publish(
        db,
        context,
        body,
        operation="convert",
        name=result_name(original, target, body.sheet_name),
        mime=MIMES[target],
        build=lambda: build_with_deadline(ext, data, resources, target, body.sheet_name),
        metadata=metadata,
        recheck=check,
        authorize_publication=authorize_publication,
    )


async def commit_agent(
    db: AsyncSession,
    context: OrgContext,
    item: ConversationArtifact,
    row: ArtifactProposal,
    agent_id: uuid.UUID | None,
):
    meta = row.validation or {}
    ext = item.extension or ""
    if (
        meta["target_format"] not in targets(ext)
        or not row.preview
        or engine_id(ext, meta["target_format"]) != meta["engine"]
    ):
        raise HTTPException(409, "CONVERSION_CHANGED")
    await document_resources.read_resources(db, context, item.id, row.base_version_id)
    version = await working_copies.register_document(
        db,
        context,
        row.target_id,
        agent_id,
        name=meta["filename"],
        mime=MIMES[meta["target_format"]],
        data=row.preview,
        operation="convert",
        publication_id=row.id,
        metadata={
            **meta,
            "actor_kind": "agent",
            "source_id": str(item.id),
            "source_kind": "artifact",
            "source_sha256": meta["base_sha256"],
        },
    )
    result = working_copies.version_result(version)
    row.result = result
    row.preview = None
    await db.commit()
    return result, True
