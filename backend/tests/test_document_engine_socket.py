import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.config import settings
from app.services.artifacts import document_engine as engine


@pytest.fixture
def socket_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "artifact_revisions", True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings, "document_engine_socket_dir", ".")
    for kind, name in enumerate(("engine", "hangul", "print")):
        monkeypatch.setattr(settings, f"document_{name}_image", "sha256:" + str(kind) * 64)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(side_effect=AssertionError))
    return Path()


@asynccontextmanager
async def worker(root, kind, pin, answer):
    path = root / kind
    path.mkdir()
    received = asyncio.Queue()

    async def handle(reader, writer):
        try:
            writer.write(pin.encode())
            await writer.drain()
            header = await reader.read(4)
            if not header:
                await received.put(None)
                return
            data = await reader.readexactly(int.from_bytes(header, "big"))
            await received.put(json.loads(data))
            writer.write(answer)
            await writer.drain()
        finally:
            writer.close()

    async with await asyncio.start_unix_server(handle, path=path / "engine.sock"):
        yield received


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "action", "target"),
    [("office", "create", "docx"), ("hangul", "create", "hwpx"), ("print", "print", "pdf")],
)
async def test_pinned_socket_routes_without_local_docker(socket_dir, kind, action, target):
    pin = engine.image("print" if action == "print" else target)
    async with worker(socket_dir, kind, pin, b"\x00\x00\x00\x00\x02ok") as requests:
        assert await engine.run(action, "md", target, b"draft") == b"ok"
        assert (await requests.get())["data"] == "ZHJhZnQ="


@pytest.mark.asyncio
async def test_old_service_does_not_receive_document(socket_dir):
    async with worker(socket_dir, "office", "sha256:" + "e" * 64, b"") as requests:
        with pytest.raises(HTTPException, match="DOCUMENT_ENGINE_CHANGED"):
            await engine.run("create", "md", "docx", b"private")
        assert await asyncio.wait_for(requests.get(), 2) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply", "status"),
    [
        (b"\x00\x00\x00\x00\x02a", 503),
        (b"\x00\xff\xff\xff\xff", 413),
        (b"\x14", 503),
        (b"\x01", 422),
    ],
)
async def test_no_partial_result_or_fallback(socket_dir, reply, status):
    async with worker(socket_dir, "office", engine.image("docx"), reply):
        with pytest.raises(HTTPException) as error:
            await engine.run("create", "md", "docx", b"test")
        assert error.value.status_code == status


@pytest.mark.asyncio
async def test_missing_socket_only_blocks_engine_call(socket_dir):
    with pytest.raises(HTTPException, match="DOCUMENT_ENGINE_UNAVAILABLE"):
        await engine.run("create", "md", "docx", b"test")


@pytest.mark.asyncio
async def test_capabilities_only_offer_matching_services(socket_dir, client, monkeypatch):
    monkeypatch.setattr(settings, "document_sheet_charts_enabled", True)
    monkeypatch.setattr(settings, "document_slide_charts_enabled", False)
    async with (
        worker(socket_dir, "office", engine.image("docx"), b"") as office,
        worker(socket_dir, "hangul", "sha256:" + "e" * 64, b"") as hangul,
    ):
        result = (await client.get("/api/documents/capabilities")).json()
        assert result["generation"] == ["docx", "pptx", "xlsx"]
        assert result["charts"] == {"xlsx": True, "pptx": False}
        assert "hwpx" not in result["editors"]
        assert "pdf" not in result["editors"]
        assert "docx" not in result["conversions"]
        for stream in (office, hangul):
            assert await asyncio.wait_for(stream.get(), 2) is None
    result = (await client.get("/api/documents/capabilities")).json()
    assert "generation" not in result
    assert result["conversions"] == {}
    assert "md" in result["editors"]
