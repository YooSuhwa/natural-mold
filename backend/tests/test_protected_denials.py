from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.runtime import get_authz
from app.config import settings
from tests.conftest import TEST_USER_ID, TestSession
from tests.rooms.direct_work_fixture import make_direct_work


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "status"),
    [
        ("/api/auth/me/avatar-image", 401),
        ("/api/agents/{id}/image", 401),
        (
            "/api/conversations/{id}/artifacts/{id}/content",
            401,
        ),
        (
            "/api/conversations/{id}/artifacts/{id}/download",
            401,
        ),
        ("/api/artifacts/{id}/content", 401),
        ("/api/artifacts/{id}/download", 401),
        ("/api/documents/attachments", 401),
        ("/api/artifacts/{id}/versions", 401),
        (
            "/api/conversations/{id}/runs/{id}/documents",
            401,
        ),
        (
            "/api/conversations/{id}/messages/{id}/evidence",
            401,
        ),
        (
            "/api/artifacts/{id}/versions/{id}/fields",
            401,
        ),
        (
            "/api/artifacts/{id}/proposals/{id}",
            401,
        ),
        (
            "/api/artifacts/{id}/proposals/{id}/preview",
            401,
        ),
        ("/api/builder/{id}/image/sample.png", 401),
        (
            "/api/conversations/{id}/goal/artifacts/{id}/versions/{id}/download",
            401,
        ),
        ("/api/conversations/{id}/files/sample.png", 401),
        ("/api/memories/export", 401),
        ("/api/mcp-servers/export", 401),
        (
            "/api/admin/tenants/{id}/exports/{id}/download",
            401,
        ),
        ("/api/shares/{token}", 404),
        ("/api/shares/{token}/messages", 404),
        ("/api/shares/{token}/artifacts", 404),
        (
            "/api/shares/{token}/artifacts/{id}",
            404,
        ),
        (
            "/api/shares/{token}/artifacts/{id}/content",
            404,
        ),
        (
            "/api/shares/{token}/artifacts/{id}/download",
            404,
        ),
        (
            "/api/rooms/{id}/authors/agent/{id}/avatar",
            401,
        ),
        ("/api/rooms/{id}/files", 401),
        ("/api/rooms/{id}/files/candidates", 401),
        (
            "/api/rooms/{id}/files/candidates/{id}/preview",
            401,
        ),
        (
            "/api/rooms/{id}/files/{id}/preview",
            401,
        ),
        (
            "/api/rooms/{id}/files/{id}/download",
            401,
        ),
        ("/api/notifications/{id}/result", 401),
        (
            "/api/skill-builder/{id}/files/content?path=sample.md",
            401,
        ),
        ("/api/skills/{id}/content", 401),
        ("/api/skills/{id}/export", 401),
        ("/api/skills/{id}/files/sample.png", 401),
        (
            "/api/skills/{id}/revisions/{id}/files/content?path=sample.md",
            401,
        ),
        ("/api/uploads/{id}", 401),
        ("/api/uploads/{id}/content", 401),
    ],
)
async def test_protected_denial(raw_client, monkeypatch, url, status):
    monkeypatch.setattr("app.services.audit_service.async_session", TestSession)
    response = await raw_client.get(url.format(id=TEST_USER_ID, token="b" * 43))
    assert response.status_code == status
    assert response.headers.get_list("cache-control") == ["private, no-store"]


def _center(content: bytes) -> tuple[int, ...]:
    with Image.open(BytesIO(content)) as preview:
        pixel = preview.convert("RGB").getpixel((preview.width // 2, preview.height // 2))
    assert isinstance(pixel, tuple)
    return pixel


@pytest.mark.asyncio
async def test_room_agent_thumbnail_follows_the_stored_path_and_denies_3d_rows_without_it(
    client: AsyncClient,
    db: AsyncSession,
    test_app: FastAPI,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr(settings, "agent_image_dir", str(tmp_path))
    work = await make_direct_work(db)
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: work.authz)
    agent = work.agents[0]
    folder = tmp_path / str(agent.id)
    folder.mkdir()
    Image.new("RGB", (64, 64), (0, 0, 255)).save(folder / "avatar.png")
    render = folder / f"render-{uuid4()}.png"
    Image.new("RGB", (512, 512), (255, 0, 0)).save(render)
    agent.image_path, agent.image_source = str(render), "3d"
    await db.commit()
    avatar = f"/api/rooms/{work.room.id}/authors/agent/{agent.id}/avatar"

    stored = await client.get(avatar)
    assert stored.status_code == 200, stored.text
    assert stored.headers["cache-control"] == "private, no-store"
    red, _green, blue = _center(stored.content)
    assert red > 200 and blue < 60

    render.unlink()
    missing = await client.get(avatar)
    assert missing.status_code == 404
    assert missing.headers.get_list("cache-control") == ["private, no-store"]

    agent.image_source = None
    await db.commit()
    legacy = await client.get(avatar)
    assert legacy.status_code == 200
    red, _green, blue = _center(legacy.content)
    assert blue > 200 and red < 60
