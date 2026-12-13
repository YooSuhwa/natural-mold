"""Tests for app.routers.uploads — file upload + retrieval."""

from __future__ import annotations

import io
import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.message_attachment import MessageAttachment
from app.models.user import User
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID  # noqa: F401  — import side effects


@pytest.mark.asyncio
async def test_upload_text_file_roundtrip(client: AsyncClient, tmp_path: Path):
    settings.upload_dir = str(tmp_path / "uploads")

    files = {"file": ("hello.txt", io.BytesIO(b"hi there"), "text/plain")}
    resp = await client.post("/api/uploads", files=files)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["filename"] == "hello.txt"
    assert body["mime_type"] == "text/plain"
    assert body["size_bytes"] == 8
    assert body["url"].startswith("/api/uploads/")

    upload_id = body["id"]
    resp = await client.get(f"/api/uploads/{upload_id}")
    assert resp.status_code == 200
    assert resp.content == b"hi there"
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert "attachment" in resp.headers.get("content-disposition", "")


@pytest.mark.asyncio
async def test_upload_rejects_unsupported_mime(client: AsyncClient, tmp_path: Path):
    settings.upload_dir = str(tmp_path / "uploads")
    files = {"file": ("bad.bin", io.BytesIO(b"\x00\x01"), "application/octet-stream")}
    resp = await client.post("/api/uploads", files=files)
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_get_upload_disposition_inline_only_for_preview_safe_types(
    client: AsyncClient, tmp_path: Path
):
    """Images/PDF render inline; html/svg are forced to attachment (anti-XSS)."""

    settings.upload_dir = str(tmp_path / "uploads")
    cases = [
        ("a.png", "image/png", "inline"),
        ("b.svg", "image/svg+xml", "attachment"),
        ("c.html", "text/html", "attachment"),
        ("d.svg", "image/svg+XML", "attachment"),
        ("e.svg", "image/svg+xml; charset=utf-8", "attachment"),
    ]
    for name, mime, expected in cases:
        files = {"file": (name, io.BytesIO(b"<x/>"), mime)}
        upload_id = (await client.post("/api/uploads", files=files)).json()["id"]
        resp = await client.get(f"/api/uploads/{upload_id}")
        assert resp.status_code == 200
        assert resp.headers.get("x-content-type-options") == "nosniff"
        assert expected in resp.headers.get("content-disposition", ""), (name, mime)


@pytest.mark.asyncio
async def test_get_upload_content_returns_text_for_text_uploads(
    client: AsyncClient, tmp_path: Path
):
    settings.upload_dir = str(tmp_path / "uploads")
    files = {"file": ("notes.md", io.BytesIO(b"# Title\n\nbody"), "text/markdown")}
    upload_id = (await client.post("/api/uploads", files=files)).json()["id"]

    resp = await client.get(f"/api/uploads/{upload_id}/content")
    assert resp.status_code == 200
    body = resp.json()
    assert body["text"] == "# Title\n\nbody"
    assert body["truncated"] is False


@pytest.mark.asyncio
async def test_get_upload_content_404_for_non_text(client: AsyncClient, tmp_path: Path):
    settings.upload_dir = str(tmp_path / "uploads")
    files = {"file": ("a.png", io.BytesIO(b"\x89PNG\r\n"), "image/png")}
    upload_id = (await client.post("/api/uploads", files=files)).json()["id"]
    assert (await client.get(f"/api/uploads/{upload_id}/content")).status_code == 404


@pytest.mark.asyncio
async def test_get_upload_other_user_is_404(client: AsyncClient, db: AsyncSession, tmp_path: Path):
    """Phase 0: a row owned by someone else is indistinguishable from missing.

    The file exists on disk, so a 200 would leak it if the ownership guard were
    absent — we assert 404 (parity with a missing row, no enumeration oracle).
    """

    other_id = uuid.UUID("00000000-0000-0000-0000-0000000000ff")
    db.add(User(id=other_id, email="other@test.com", name="Other"))
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    upload_id = uuid.uuid4()
    storage_path = upload_dir / f"{upload_id}.txt"
    storage_path.write_bytes(b"secret bytes")
    db.add(
        MessageAttachment(
            id=upload_id,
            user_id=other_id,
            filename="secret.txt",
            mime_type="text/plain",
            size_bytes=12,
            storage_path=str(storage_path),
            url=f"/api/uploads/{upload_id}",
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
        )
    )
    await db.commit()

    resp = await client.get(f"/api/uploads/{upload_id}")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_get_upload_requires_auth(raw_client: AsyncClient):
    """Phase 0: the real JWT path rejects an unauthenticated fetch with 401."""

    resp = await raw_client.get(f"/api/uploads/{uuid.uuid4()}")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_hangul_text_preview_rechecks_bytes_and_exposes_nested_cells(
    client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from unittest.mock import AsyncMock

    from app.routers import uploads
    from app.services import hangul_preview

    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    monkeypatch.setattr(uploads, "worker_available", lambda: True)
    data = (
        bytes.fromhex("D0CF11E0A1B11AE1") + "FileHeader".encode("utf-16le") + b"HWP Document File"
    )
    upload = await client.post(
        "/api/uploads", files={"file": ("report.hwp", data, "application/x-hwp")}
    )
    assert upload.status_code == 201
    url = upload.json()["url"] + "/content"
    parser = AsyncMock(
        return_value=(
            "<table><tr><td>서명<table><tr><td>가람</td></tr></table></td></tr></table>",
            0,
        )
    )
    monkeypatch.setattr(hangul_preview, "parse_document", parser)
    preview = await client.get(url)
    assert preview.status_code == 200
    assert preview.headers["cache-control"] == "private, no-store"
    assert preview.json()["text"] == "서명\n가람"
    path = await asyncio.to_thread(lambda: next(tmp_path.rglob("*.hwp")))
    await asyncio.to_thread(path.write_bytes, b"changed")
    assert (await client.get(url)).status_code == 404
    parser.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(("limit", "prefix", "truncated"), [(4, "한", True), (6, "한글", False)])
async def test_upload_preview_boundary(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    limit: int,
    prefix: str,
    truncated: bool,
):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(settings, "artifact_preview_max_text_bytes", limit)
    raw = "한글".encode()
    uploaded = await client.post("/api/uploads", files={"file": ("memo.md", raw, "text/markdown")})
    path = uploaded.json()["url"]
    preview = (await client.get(f"{path}/content")).json()
    assert preview["text"] == prefix
    assert preview["truncated"] is truncated
    assert (await client.get(path)).content == raw
