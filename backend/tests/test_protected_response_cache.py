import pytest
from PIL import Image

from app.config import settings
from tests.artifact_test_helpers import seed_artifact_conversation
from tests.conftest import TestSession


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("variant", "partial", "guest", "status"),
    [
        ("original", False, False, 200),
        ("preview", False, False, 200),
        ("original", True, False, 206),
        ("original", False, True, 401),
    ],
)
async def test_file_cache(
    client, raw_client, tmp_path, monkeypatch, variant, partial, guest, status
):
    monkeypatch.setattr("app.services.audit_service.async_session", TestSession)
    cid, _ = await seed_artifact_conversation()
    monkeypatch.setattr(settings, "conversation_output_dir", str(tmp_path))
    directory = tmp_path / str(cid)
    directory.mkdir()
    Image.new("RGB", (1200, 800), "blue").save(directory / "example.png")
    url = f"/api/conversations/{cid}/files/example.png"
    http = raw_client if guest else client
    headers = {"Range": "bytes=0-4"} if partial else {}
    res = await http.get(url, params={"variant": variant}, headers=headers)
    assert res.status_code == status
    if partial:
        assert len(res.content) == 5
    if variant == "preview":
        assert res.headers["content-type"] == "image/webp"
    assert res.headers.get_list("cache-control") == ["private, no-store"]


def test_protected_routes_exist():
    from fastapi.routing import APIRoute

    from app.main import create_app
    from app.security.protected_responses import PROTECTED_ROUTES

    routes = {
        (method, route.path)
        for route in create_app().routes
        if isinstance(route, APIRoute)
        for method in route.methods
    }
    assert len(PROTECTED_ROUTES) == 39
    assert routes >= PROTECTED_ROUTES


@pytest.mark.parametrize("status", [200, 204, 206, 304, 401, 403, 404, 410, 416, 422, 503])
async def test_pre_routing_response(status):
    from httpx import ASGITransport, AsyncClient
    from starlette.responses import Response

    from app.observability.request_context import RequestContextMiddleware

    reply = Response(status_code=status, headers={"Cache-Control": "public", "ETag": '"v1"'})
    reply.headers.append("Cache-Control", "immutable")

    async def early(scope, receive, send):
        # The middleware mutates the start message, so allocate headers per request.
        response = Response(status_code=status)
        response.raw_headers = reply.raw_headers.copy()
        await response(scope, receive, send)

    transport = ASGITransport(app=RequestContextMiddleware(early), root_path="/prefix")
    async with AsyncClient(transport=transport, base_url="https://test/prefix/") as http:
        path = "api/conversations/123/files/sub/문서.png?variant=preview"
        response = await http.get(path)
        assert response.status_code == status
        assert response.headers.get_list("cache-control") == ["private, no-store"]
        assert response.headers["etag"] == '"v1"'
        for other in [await http.post(path), await http.get("api/uploads/a/content/extra")]:
            assert other.headers.get_list("cache-control") == ["public", "immutable"]


async def test_unhandled_error_outside_request_middleware():
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.exception_handlers import register_exception_handlers

    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/api/uploads/{upload_id}")
    async def broken(upload_id: str):
        raise RuntimeError("private data")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="https://test") as http:
        response = await http.get("/api/uploads/a")
    assert response.status_code == 500
    assert "private data" not in response.text
    assert response.headers.get_list("cache-control") == ["private, no-store"]


@pytest.mark.parametrize(
    ("suffix", "headers", "status"),
    [
        ("report.txt", {"Range": "bytes=100-"}, 416),
        ("report.txt?variant=unknown", {}, 422),
        (".MoLdY-WoRk/report.txt", {}, 404),
        ("report.txt", {}, 200),
    ],
)
async def test_nested_file_cache(client, tmp_path, monkeypatch, suffix, headers, status):
    monkeypatch.setattr("app.services.audit_service.async_session", TestSession)
    cid, _ = await seed_artifact_conversation()
    monkeypatch.setattr(settings, "conversation_output_dir", str(tmp_path))
    directory = tmp_path / str(cid) / "sub"
    hidden = directory / ".MoLdY-WoRk"
    hidden.mkdir(parents=True)
    for root in (directory, hidden):
        (root / "report.txt").write_bytes(b"private text")
    response = await client.get(f"/api/conversations/{cid}/files/sub/{suffix}", headers=headers)
    assert response.status_code == status
    assert response.headers.get_list("cache-control") == ["private, no-store"]
    if status == 200:
        assert response.content == b"private text"
        assert response.headers["etag"]
    else:
        assert b"private text" not in response.content
