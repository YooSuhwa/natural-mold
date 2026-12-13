"""B-15 on real PostgreSQL: a refresh racing last-company removal cannot leak a session.

Rotation exclusively locks the user row before the token row; company exit holds the
user row FOR UPDATE before revoking. A rotation that already holds its token lock
therefore makes the exit wait, and the exit then revokes the freshly minted leg.
Runs only in the disposable PostgreSQL lane (``-m integration``).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.auth.jwt import create_refresh_token
from app.config import settings
from app.dependencies import CurrentUser
from app.models.organization import (
    Organization,
    OrganizationMember,
    Tenant,
    TenantMember,
    TenantRoleGrant,
)
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.services import auth_service
from app.services.tenants.member_exit import TenantMemberExitRequest, exit_tenant_member
from tests.login_fixture import fixture_login


@pytest.fixture
async def maker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(settings.database_url)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def _request() -> Request:
    return Request(
        {"type": "http", "headers": [(b"user-agent", b"race")], "client": ("127.0.0.1", 1)}
    )


async def _seed(db: AsyncSession) -> tuple[Tenant, CurrentUser, User, str]:
    suffix = uuid.uuid4().hex[:10]
    actor = User(email=f"race-admin-{suffix}@example.com", name="Race admin")
    target = User(email=f"race-member-{suffix}@example.com", name="Race member")
    tenant = Tenant(name="Race", slug=f"race-{suffix}", secrets_namespace=f"race-{suffix}")
    db.add_all([actor, target, tenant])
    await db.flush()
    org = Organization(tenant_id=tenant.id, name="Race org", slug=f"race-org-{suffix}")
    db.add(org)
    await db.flush()
    login = fixture_login(target.id)
    db.add(login)
    await db.flush()
    token, _jti, digest = create_refresh_token(target.id, sid=login.id)
    db.add_all(
        [
            TenantMember(tenant_id=tenant.id, user_id=actor.id),
            TenantMember(tenant_id=tenant.id, user_id=target.id),
            TenantRoleGrant(
                tenant_id=tenant.id, user_id=actor.id, role="admin", granted_by=actor.id
            ),
            OrganizationMember(org_id=org.id, tenant_id=tenant.id, user_id=target.id),
            RefreshToken(
                user_id=target.id,
                token_hash=digest,
                login_session_id=login.id,
                expires_at=datetime.now(UTC) + timedelta(days=1),
            ),
        ]
    )
    await db.commit()
    principal = CurrentUser(id=actor.id, email=actor.email, name=actor.name)
    return tenant, principal, target, token


async def test_rotation_holding_token_lock_cannot_outlive_company_exit(
    maker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    async with maker() as setup:
        tenant, actor, target, token = await _seed(setup)
    locked, release = asyncio.Event(), asyncio.Event()
    original = auth_service._perform_rotation

    async def paused(*args: object, **kwargs: object) -> tuple[str, str, str]:
        locked.set()
        await release.wait()
        return await original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(auth_service, "_perform_rotation", paused)

    async def rotate() -> None:
        async with maker() as db:
            await auth_service.rotate_refresh(db, token, _request())
            await db.commit()

    async def remove() -> None:
        async with maker() as db:
            await exit_tenant_member(TenantMemberExitRequest(db, tenant.id, target.id, actor))
            await db.commit()

    rotation = asyncio.create_task(rotate())
    await asyncio.wait_for(locked.wait(), 10)
    removal = asyncio.create_task(remove())
    await asyncio.sleep(0.5)
    assert not removal.done()
    release.set()
    await asyncio.wait_for(asyncio.gather(rotation, removal), 20)

    async with maker() as db:
        active = await db.scalar(
            select(func.count())
            .select_from(RefreshToken)
            .where(RefreshToken.user_id == target.id, RefreshToken.revoked_at.is_(None))
        )
    assert active == 0


@pytest.mark.parametrize("first", ["refresh", "logout"])
async def test_refresh_logout_serialized(maker, monkeypatch, first):
    from app.exceptions import AppError
    from app.models.login_session import LoginSession
    from tests.login_fixture import fixture_sid

    async with maker() as db:
        _, _, actor, token = await _seed(db)
        _, other, _ = await auth_service.issue_tokens(db, actor, _request())
        await db.commit()
    sid = fixture_sid(actor.id)
    locked = asyncio.Event()
    second_entered = asyncio.Event()
    original = auth_service._locked_user

    async def gate(db, user_id):
        if not locked.is_set():
            user = await original(db, user_id)
            locked.set()
            await asyncio.wait_for(second_entered.wait(), 10)
            return user
        second_entered.set()
        return await original(db, user_id)

    monkeypatch.setattr(auth_service, "_locked_user", gate)

    async def change(operation):
        async with maker() as db:
            if operation == "logout":
                await auth_service.end_login(db, actor.id, actor.session_version, sid, None, None)
            else:
                try:
                    await auth_service.rotate_refresh(db, token, _request())
                except AppError as exc:
                    assert first == "logout" and exc.status == 401
                    return "denied"
            await db.commit()
            return "ok"

    a = asyncio.create_task(change(first))
    await asyncio.wait_for(locked.wait(), 10)
    b = asyncio.create_task(change("logout" if first == "refresh" else "refresh"))
    outcomes = await asyncio.wait_for(asyncio.gather(a, b), 15)
    assert outcomes == ["ok", "denied" if first == "logout" else "ok"]
    async with maker() as db:
        assert (await db.get(LoginSession, sid)).revoked_at is not None
        assert (
            await db.scalar(
                select(RefreshToken).where(
                    RefreshToken.login_session_id == sid, RefreshToken.revoked_at.is_(None)
                )
            )
            is None
        )
        await auth_service.rotate_refresh(db, other, _request())


@pytest.mark.parametrize("tabs", [2, 3])
async def test_legacy_refresh_race_attaches_one_login_and_preserves_the_other(
    maker, monkeypatch, tabs
):
    from app.auth import jwt
    from app.models.login_session import LoginSession

    now = datetime.now(UTC)
    monkeypatch.setattr(settings, "auth_sid_cutover_at", int(now.timestamp()) - 1)
    async with maker() as db:
        _, _, actor, other = await _seed(db)
        monkeypatch.setattr(jwt, "_now", lambda: now - timedelta(seconds=5))
        _, legacy, _ = await auth_service.issue_tokens(db, actor, _request())
        await db.commit()
    monkeypatch.setattr(jwt, "_now", lambda: now)
    assert jwt.decode_token(legacy, expected_type="refresh").sid is None
    start = asyncio.Barrier(tabs)

    async def renew():
        async with maker() as db:
            await start.wait()
            access, refresh, csrf, _ = await auth_service.rotate_refresh(db, legacy, _request())
            await db.commit()
            sid = jwt.decode_token(access, expected_type="access").sid
            assert sid and jwt.decode_token(refresh, expected_type="refresh").sid == sid
            assert jwt.decode_token(csrf, expected_type="csrf").sid == sid
            return sid

    logins = await asyncio.wait_for(asyncio.gather(*(renew() for _ in range(tabs))), 15)
    assert len(set(logins)) == 1
    one = logins[0]
    async with maker() as db:
        assert (
            await db.scalar(
                select(func.count())
                .select_from(LoginSession)
                .where(LoginSession.user_id == actor.id)
            )
            == 2
        )
        await auth_service.end_login(db, actor.id, actor.session_version, None, legacy, None)
        await db.commit()
    async with maker() as db:
        assert not await db.scalar(
            select(RefreshToken).where(
                RefreshToken.login_session_id == one, RefreshToken.revoked_at.is_(None)
            )
        )
        await auth_service.rotate_refresh(db, other, _request())
