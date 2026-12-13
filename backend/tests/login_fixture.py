"""Signed credentials for tests that manually seed an actor instead of calling login."""

from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from app.auth.jwt import create_access_token, create_csrf_token
from app.models.login_session import LoginSession


def fixture_sid(user_id: UUID) -> UUID:
    # Paired CSRF and access helpers represent the same browser in these fixtures.
    return uuid5(NAMESPACE_URL, f"moldy.fixture.login/{user_id}")


def fixture_login(user_id: UUID) -> LoginSession:
    return LoginSession(
        id=fixture_sid(user_id), user_id=user_id, expires_at=datetime.now(UTC) + timedelta(days=1)
    )


async def fixture_access(user_id: UUID, *, is_super_user: bool = False, sessions=None) -> str:
    if sessions is None:
        from tests.sqlite_test_engine import TestSession

        sessions = TestSession
    async with sessions() as db:
        if await db.get(LoginSession, fixture_sid(user_id)) is None:
            db.add(fixture_login(user_id))
            await db.commit()
    return create_access_token(user_id, sid=fixture_sid(user_id), is_super_user=is_super_user)


def fixture_csrf(user_id: UUID) -> str:
    return create_csrf_token(user_id, sid=fixture_sid(user_id))
