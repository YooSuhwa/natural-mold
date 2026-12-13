import pytest

from app.config import settings
from tests.conftest import TestSession, register_session


@pytest.mark.asyncio
async def test_logout_invalidates_bearer(raw_client, monkeypatch):
    monkeypatch.setattr("app.services.audit_service.async_session", TestSession)
    session = await register_session(raw_client, email="testperson@example.com", name="Unit")
    token = session.cookies[settings.cookie_name_access]
    auth = {"Authorization": f"Bearer {token}"}
    raw_client.cookies.clear()
    assert (await raw_client.get("/api/auth/me", headers=auth)).status_code == 200
    session.apply(raw_client)
    response = await raw_client.post("/api/auth/logout", headers=session.headers())
    assert response.status_code == 200
    raw_client.cookies.clear()
    assert (await raw_client.get("/api/auth/me", headers=auth)).status_code == 401


@pytest.mark.parametrize("refresh_cookie", ["other", "missing", "same"])
async def test_logout_targets_only_access_session(raw_client, refresh_cookie, monkeypatch):
    from sqlalchemy import select

    from app.auth.jwt import decode_token
    from app.models.login_session import LoginSession
    from app.models.refresh_token import RefreshToken

    monkeypatch.setattr("app.services.audit_service.async_session", TestSession)
    at, rt, csrf = (
        settings.cookie_name_access,
        settings.cookie_name_refresh,
        settings.cookie_name_csrf,
    )
    email = "twodevices@example.com"
    first = await register_session(raw_client, email=email, name="Unit")
    me = await raw_client.get("/api/auth/me")
    context = me.headers["X-Logout-Context"]
    assert me.headers["cache-control"] == "private, no-store"
    assert "sid" not in me.json() and "login_session_id" not in me.json()
    sid = decode_token(first.cookies[at], expected_type="access").sid
    assert sid is not None and str(sid) not in context and len(context) == 64
    assert sid == decode_token(first.cookies[rt], expected_type="refresh").sid
    assert sid == decode_token(first.csrf, expected_type="csrf").sid
    second = await raw_client.post(
        "/api/auth/login", json={"email": email, "password": "correct horse"}
    )
    assert second.status_code == 200
    assert decode_token(second.cookies[at], expected_type="access").sid != sid
    denied = await raw_client.post(
        "/api/auth/logout",
        headers={"X-CSRF-Token": second.cookies[csrf], "X-Logout-Context": context},
    )
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "logout_context_mismatch"
    assert not denied.headers.get_list("set-cookie")
    first.apply(raw_client)
    raw_client.cookies.set(csrf, second.cookies[csrf])
    mixed = await raw_client.post(
        "/api/auth/logout", headers={"X-CSRF-Token": second.cookies[csrf]}
    )
    assert mixed.status_code == 403 and mixed.json()["error"]["code"] == "csrf_mismatch"
    first.apply(raw_client)
    rotated = await raw_client.post("/api/auth/refresh")
    assert rotated.status_code == 200
    assert decode_token(rotated.cookies[rt], expected_type="refresh").sid == sid
    raw_client.cookies.clear()
    for name in (at, csrf):
        raw_client.cookies.set(name, rotated.cookies[name])
    if refresh_cookie != "missing":
        raw_client.cookies.set(rt, (second if refresh_cookie == "other" else rotated).cookies[rt])
    signed_out = await raw_client.post(
        "/api/auth/logout",
        headers={"X-CSRF-Token": rotated.cookies[csrf], "X-Logout-Context": context},
    )
    assert signed_out.status_code == 200 and signed_out.json() == {"ok": True}
    assert len(signed_out.headers.get_list("set-cookie")) == 4
    async with TestSession() as db:
        assert (await db.get_one(LoginSession, sid)).revoke_reason == "logout"
        assert not await db.scalar(
            select(RefreshToken).where(
                RefreshToken.login_session_id == sid, RefreshToken.revoked_at.is_(None)
            )
        )
    for previous in (first.cookies, rotated.cookies):
        raw_client.cookies.clear()
        raw_client.cookies.set(at, previous[at])
        raw_client.cookies.set(rt, previous[rt])
        assert (await raw_client.get("/api/auth/me")).status_code == 401
        assert (await raw_client.post("/api/auth/refresh")).status_code == 401
    raw_client.cookies.clear()
    raw_client.cookies.set(at, second.cookies[at])
    raw_client.cookies.set(rt, second.cookies[rt])
    assert (await raw_client.get("/api/auth/me")).status_code == 200
    assert (await raw_client.post("/api/auth/refresh")).status_code == 200


async def test_logout_preflight(raw_client):
    headers = {
        "Origin": settings.cors_origins_list[0],
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "X-CSRF-Token, X-Logout-Context",
    }
    response = await raw_client.options("/api/auth/logout", headers=headers)
    assert response.status_code == 200
    assert "x-logout-context" in response.headers["access-control-allow-headers"].lower()
    await register_session(raw_client, email="browser@example.com", name="Unit")
    me = await raw_client.get("/api/auth/me", headers={"Origin": headers["Origin"]})
    assert "x-logout-context" in me.headers["access-control-expose-headers"].lower()


@pytest.mark.parametrize("malformed", [None, "", "not-a-session"])
def test_explicit_invalid_sid_is_never_legacy(monkeypatch, malformed):
    import uuid

    from app.auth import jwt

    monkeypatch.setattr(settings, "auth_sid_cutover_at", 4102444800)
    token = jwt.create_access_token(uuid.uuid4(), sid=None)
    payload = jwt.decode_token(token, expected_type="access")
    with pytest.raises(jwt.InvalidTokenError):
        jwt.decode_token(
            jwt._encode({**payload.model_dump(), "sid": malformed}), expected_type="access"
        )


@pytest.mark.parametrize("first", ["refresh", "logout"])
async def test_old_cookie_gets_one_login_even_when_reused(raw_client, monkeypatch, first):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select

    from app.auth import jwt
    from app.models.login_session import LoginSession
    from app.models.refresh_token import RefreshToken

    monkeypatch.setattr("app.services.audit_service.async_session", TestSession)
    now = datetime.now(UTC)
    monkeypatch.setattr(settings, "auth_sid_cutover_at", int(now.timestamp()) - 1)
    monkeypatch.setattr(jwt, "_now", lambda: now - timedelta(minutes=1))
    legacy = await register_session(raw_client, email="old@example.com", name="Unit")
    assert jwt.decode_token(legacy.csrf, expected_type="csrf").sid is None
    monkeypatch.setattr(jwt, "_now", lambda: now)
    if first == "refresh":
        for _ in range(2):
            legacy.apply(raw_client)
            leg = await raw_client.post("/api/auth/refresh")
            assert leg.status_code == 200
            assert jwt.decode_token(leg.json()["csrf_token"], expected_type="csrf").sid
    legacy.apply(raw_client)
    assert (await raw_client.post("/api/auth/logout", headers=legacy.headers())).status_code == 200
    legacy.apply(raw_client)
    assert (await raw_client.post("/api/auth/refresh")).status_code == 401
    async with TestSession() as db:
        row = (await db.scalars(select(LoginSession))).one()
        assert row.revoke_reason == "logout"
        assert all(
            t.login_session_id == row.id and t.revoked_at is not None
            for t in await db.scalars(select(RefreshToken))
        )


@pytest.mark.parametrize("state", ["missing", "foreign", "expired"])
async def test_valid_signature_needs_a_current_owned_session(raw_client, monkeypatch, state):
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from app.auth.jwt import create_access_token
    from app.models.login_session import LoginSession
    from tests.conftest import make_user

    monkeypatch.setattr("app.services.audit_service.async_session", TestSession)
    async with TestSession() as db:
        user = await make_user(db)
        sid = uuid4()
        if state != "missing":
            owner = await make_user(db) if state == "foreign" else user
            expires = datetime.now(UTC) + timedelta(hours=-1 if state == "expired" else 1)
            db.add(LoginSession(id=sid, user_id=owner.id, expires_at=expires))
        await db.commit()
        access = create_access_token(user.id, sid=sid)
    response = await raw_client.get("/api/auth/me", headers={"Authorization": f"Bearer {access}"})
    assert response.status_code == 401


@pytest.mark.parametrize("upgrade", [False, True])
@pytest.mark.parametrize("latest", [False, True])
async def test_logout_follows_the_legacy_rotation_committed_during_reader_only_rollout(
    raw_client, monkeypatch, upgrade, latest
):
    from datetime import UTC, datetime, timedelta

    from app.auth import jwt

    monkeypatch.setattr("app.services.audit_service.async_session", TestSession)
    now = datetime.now(UTC)
    monkeypatch.setattr(settings, "auth_sid_cutover_at", int(now.timestamp()) - 1)
    monkeypatch.setattr(jwt, "_now", lambda: now - timedelta(minutes=1))
    email = "reader@example.com"
    original = await register_session(raw_client, email=email, name="Reader")
    other = await raw_client.post(
        "/api/auth/login", json={"email": email, "password": "correct horse"}
    )
    assert other.status_code == 200
    original.apply(raw_client)
    rotated = await raw_client.post("/api/auth/refresh")
    assert rotated.status_code == 200
    assert jwt.decode_token(rotated.json()["csrf_token"], expected_type="csrf").sid is None
    if upgrade:
        monkeypatch.setattr(jwt, "_now", lambda: now)
        rotated = await raw_client.post("/api/auth/refresh")
        assert rotated.status_code == 200
        assert jwt.decode_token(rotated.json()["csrf_token"], expected_type="csrf").sid is not None
    if latest:
        headers = {"X-CSRF-Token": rotated.json()["csrf_token"]}
    else:
        original.apply(raw_client)
        headers = original.headers()
    ended = await raw_client.post("/api/auth/logout", headers=headers)
    assert ended.status_code == 200
    for stale in (rotated.cookies, original.cookies):
        raw_client.cookies.clear()
        raw_client.cookies.set(settings.cookie_name_refresh, stale[settings.cookie_name_refresh])
        assert (await raw_client.post("/api/auth/refresh")).status_code == 401
    raw_client.cookies.clear()
    raw_client.cookies.set(
        settings.cookie_name_refresh, other.cookies[settings.cookie_name_refresh]
    )
    assert (await raw_client.post("/api/auth/refresh")).status_code == 200
