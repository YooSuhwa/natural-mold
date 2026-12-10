from datetime import UTC, datetime
from uuid import UUID

from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from starlette.responses import StreamingResponse

from app import dependencies
from app.auth.jwt import create_access_token
from app.exception_handlers import register_exception_handlers
from app.models.user import User
from app.security.stream_session import StreamSessionMiddleware
from tests.conftest import override_get_db
from tests.sqlite_test_engine import TestSession

_USER = UUID(int=50)


async def test_open_user_stream_stops_delivering_after_a_session_change(monkeypatch):
    def open_test_session(_context):
        return TestSession()

    monkeypatch.setattr(dependencies, "tenant_session", open_test_session)
    async with TestSession() as db, db.begin():
        db.add(
            User(id=_USER, email="stream@example.com", name="Moldy", created_at=datetime.now(UTC))
        )

    app = FastAPI()
    register_exception_handlers(app)
    app.dependency_overrides[dependencies.get_db] = override_get_db
    app.add_middleware(StreamSessionMiddleware)

    @app.get("/events")
    async def events(_user=Depends(dependencies.get_current_user)):
        async def chunks():
            yield b"data: first event\n\n"
            async with TestSession() as db, db.begin():
                actor = await db.get(User, _USER)
                assert actor is not None
                actor.session_version += 1
            yield b"data: protected after reset\n\n"

        return StreamingResponse(chunks(), media_type="text/event-stream")

    token = create_access_token(_USER)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/events", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200
        assert response.content == b"data: first event\n\n"
        denied = await client.get("/events", headers={"Authorization": f"Bearer {token}"})
        assert denied.status_code == 401


async def test_non_session_streams_keep_their_frames():
    app = FastAPI()
    app.add_middleware(StreamSessionMiddleware)

    @app.get("/events")
    async def events():
        async def chunks():
            yield b"data: first event\n\n"
            yield b"data: second event\n\n"

        return StreamingResponse(chunks(), media_type="text/event-stream")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/events")
        assert response.content == b"data: first event\n\ndata: second event\n\n"
