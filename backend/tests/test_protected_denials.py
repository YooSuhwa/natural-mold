import pytest

from tests.conftest import TEST_USER_ID, TestSession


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
