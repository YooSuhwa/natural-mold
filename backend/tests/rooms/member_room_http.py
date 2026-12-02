"""Read a shared room through HTTP using the isolated database and a real member JWT."""

from collections.abc import AsyncIterator
from uuid import UUID

from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.auth.jwt import create_access_token
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.config import settings
from app.database import tenant_session
from app.dependencies import get_db
from app.main import create_app
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import TEST_ORG_ID


async def get_member_room(
    sessions: async_sessionmaker[AsyncSession], authz: AuthzService, room_id: UUID
) -> Response:
    app = create_app()

    async def database() -> AsyncIterator[AsyncSession]:
        async with tenant_session(None, maker=sessions) as db:
            # A successful GET must not finish the grant or create a membership period.
            await db.execute(text("SET TRANSACTION READ ONLY"))
            yield db

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_authz] = lambda: authz
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        client.cookies.set(settings.cookie_name_access, create_access_token(OTHER_USER_ID))
        client.cookies.set(ACTIVE_ORG_COOKIE, str(TEST_ORG_ID))
        return await client.get(f"/api/rooms/{room_id}")
