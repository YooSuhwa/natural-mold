"""Publish validated, approved skill output through the ordinary run recorder."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import tempfile
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException

from app.schemas.document_editing import MAX_EDIT_BYTES
from app.services.artifacts import document_engine, hangul, office_generation
from app.services.document_generation import _marker

SLUG = "verified-document"
SCRIPT = (
    Path(__file__).resolve().parents[1] / "seed/system_skill_packages" / SLUG / "scripts/prepare.py"
)


def supported():
    return document_engine.enabled("docx") and document_engine.enabled("hwpx")


def parse(draft: str):
    if len(draft.encode()) > 32768:
        raise ValueError
    obj = json.loads(draft)
    if (
        not isinstance(obj, dict)
        or set(obj) != {"title", "document"}
        or not isinstance(obj["document"], dict)
    ):
        raise ValueError
    ids = {"target_conversation_id": UUID(int=0), "request_id": UUID(int=0)}
    if obj["document"].get("kind") == "hwpx":
        spec = {k: v for k, v in obj["document"].items() if k != "kind"}
        if set(spec) - {"paragraphs", "headers", "rows"}:
            raise ValueError
        return "hwpx", hangul.HangulRequest.model_validate({**ids, "title": obj["title"], **spec})
    body = office_generation.OfficeRequest.model_validate({**ids, **obj})
    return body.document.kind, body


def check(data: bytes, name: str, draft: str):
    if len(draft.encode()) > 131072:
        raise ValueError("Invalid draft length")
    if json.loads(draft).get("studio_receipt") == 2:
        from app.services.document_studio import authored, sources

        original = sources.AuthorReceipt.model_validate_json(draft)
        authored.check(data, name, original)
        return original
    if "studio_receipt" in json.loads(draft):
        from app.services.document_studio import publish
        from app.services.document_studio.sources import Receipt

        receipt = Receipt.model_validate_json(draft)
        publish.check(data, name, receipt)
        return receipt
    ext, body = parse(draft)
    if name != body.title + "." + ext:
        raise ValueError
    if isinstance(body, hangul.HangulRequest):
        hangul.check_new(body, data)
    else:
        office_generation.verify(body, data)
    return None


def link(src: Path, dest: Path):
    try:
        os.link(src, dest, follow_symlinks=False)
    except FileExistsError:
        if dest.is_symlink() or not dest.is_file() or not src.samefile(dest):
            raise ValueError("Conflicting output") from None


def recover(path: Path, run: str, draft: str) -> bool:
    marker = _marker(path, run)
    cache = marker.with_suffix(".checked")
    if marker.parent.is_symlink() or marker.is_symlink() or cache.is_symlink() or path.is_symlink():
        raise ValueError
    if not cache.exists():
        if path.exists() or marker.exists():
            raise ValueError
        return False
    if not cache.is_file() or cache.stat().st_size > MAX_EDIT_BYTES:
        raise ValueError
    data = cache.read_bytes()
    check(data, path.name, draft)
    expected = json.dumps(
        {"sha256": hashlib.sha256(data).hexdigest(), "draft": draft}, ensure_ascii=False
    ).encode()
    with tempfile.NamedTemporaryFile(dir=marker.parent) as tmp:
        tmp.write(expected)
        tmp.flush()
        os.fsync(tmp.fileno())
        try:
            os.link(tmp.name, marker)
        except FileExistsError:
            if (
                marker.is_symlink()
                or not marker.is_file()
                or marker.stat().st_size != len(expected)
                or marker.read_bytes() != expected
            ):
                raise ValueError from None
    link(cache, path)
    return True


def persist(data: bytes, path: Path, run: str, draft: str):
    marker = _marker(path, run)
    if marker.parent.is_symlink():
        raise ValueError
    marker.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=marker.parent) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        with contextlib.suppress(FileExistsError):
            os.link(tmp.name, marker.with_suffix(".checked"))
    if not recover(path, run, draft):
        raise ValueError


async def publish(root: Path, run: str, draft: str) -> str:
    try:
        if not run or not supported():
            raise ValueError
        ext, body = parse(draft)
        path = root / (body.title + "." + ext)
        if not await asyncio.to_thread(recover, path, run, draft):
            pinned = document_engine.image(ext)
            if isinstance(body, hangul.HangulRequest):
                data = await hangul.build_document(body)
            else:
                data = await office_generation.build_document(body)
            if not supported() or pinned != document_engine.image(ext):
                raise ValueError
            await asyncio.to_thread(persist, data, path, run, draft)
        return json.dumps({"file": path.name, "checked": True}, ensure_ascii=False)
    except (ValueError, OSError, KeyError, HTTPException):
        return "Error: 문서의 입력값과 파일 이름, 생성 엔진 상태를 확인해 주세요."
