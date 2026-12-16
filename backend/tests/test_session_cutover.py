from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import AsyncClient

from app.auth import jwt
from app.config import settings


@pytest.mark.parametrize("kind", ["access", "refresh", "csrf"])
def test_cutover_rejects_new_legacy_issuance_and_ends_grace(monkeypatch, kind):
    user_id = uuid4()
    t0 = int(datetime.now(UTC).timestamp()) - 10
    monkeypatch.setattr(settings, "auth_sid_cutover_at", t0)
    monkeypatch.setattr(settings, "access_token_expire_minutes", 15)
    monkeypatch.setattr(settings, "csrf_token_expire_minutes", 60)
    monkeypatch.setattr(settings, "refresh_token_expire_days", 2)
    now = datetime.fromtimestamp(t0 - 1, UTC)
    monkeypatch.setattr(jwt, "_now", lambda: now)

    def create(sid):
        if kind == "refresh":
            return jwt.create_refresh_token(user_id, sid=sid)[0]
        if kind == "access":
            return jwt.create_access_token(user_id, sid=sid)
        return jwt.create_csrf_token(user_id, sid=sid)

    assert not jwt.issue_session_ids()
    old = create(None)
    now += timedelta(seconds=1)
    assert jwt.issue_session_ids()
    with pytest.raises(ValueError, match="session id required"):
        create(None)
    assert jwt.decode_token(old, expected_type=kind).sid is None
    sid = uuid4()
    current = create(sid)
    payload = jwt.decode_token(current, expected_type=kind)
    assert payload.sid == sid
    missing = payload.model_dump(exclude={"sid"})
    with pytest.raises(jwt.InvalidTokenError):
        jwt.decode_token(jwt._encode(missing), expected_type=kind)
    now += timedelta(seconds=(2 * 86400 if kind == "refresh" else 900) - 1)
    assert jwt.decode_token(old, expected_type=kind).sid is None
    now += timedelta(seconds=1)
    with pytest.raises(jwt.InvalidTokenError, match="legacy token expired"):
        jwt.decode_token(old, expected_type=kind)


@pytest.mark.parametrize(
    ("environment", "cutover", "expected", "issue"),
    [
        ("dev", None, 0, True),
        ("production", None, None, True),
        ("production", 0, 0, True),
        ("dev", 123, 123, True),
        ("production", 4102444800, 4102444800, False),
    ],
)
def test_installation_preserves_explicit_sid_rollout(
    monkeypatch: pytest.MonkeyPatch,
    environment: str,
    cutover: int | None,
    expected: int | None,
    issue: bool,
) -> None:
    monkeypatch.setattr(settings, "app_env", environment)
    monkeypatch.setattr(settings, "auth_sid_cutover_at", cutover)
    assert jwt.session_cutover() == expected
    assert jwt.issue_session_ids() is issue


def test_production_issues_sid_by_default_without_invalidating_old_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_sid_cutover_at", 4102444800)
    user = uuid4()
    old = jwt.create_access_token(user, sid=None)
    monkeypatch.setattr(settings, "auth_sid_cutover_at", None)
    assert jwt.issue_session_ids()
    assert jwt.decode_token(old, expected_type="access").sid is None
    with pytest.raises(ValueError, match="session id required"):
        jwt.create_access_token(user, sid=None)


async def test_unscheduled_production_refresh_upgrades_only_that_login(
    raw_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.conftest import TestSession, register_session

    monkeypatch.setattr("app.services.audit_service.async_session", TestSession)
    monkeypatch.setattr(settings, "auth_sid_cutover_at", 4102444800)
    email = "sid-upgrade@example.com"
    legacy = await register_session(raw_client, email=email, name="Legacy")
    access = settings.cookie_name_access
    assert jwt.decode_token(legacy.cookies[access], expected_type="access").sid is None

    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "auth_sid_cutover_at", None)
    assert (await raw_client.get("/api/auth/me")).status_code == 200
    upgraded = await raw_client.post("/api/auth/refresh")
    assert upgraded.status_code == 200
    upgraded_access = upgraded.cookies[access]
    sid = jwt.decode_token(upgraded_access, expected_type="access").sid
    assert sid is not None
    assert (
        jwt.decode_token(
            upgraded.cookies[settings.cookie_name_refresh], expected_type="refresh"
        ).sid
        == sid
    )
    assert jwt.decode_token(upgraded.json()["csrf_token"], expected_type="csrf").sid == sid
    raw_client.cookies.clear()
    current = await raw_client.post(
        "/api/auth/login", json={"email": email, "password": "correct horse"}
    )
    assert current.status_code == 200
    token = current.cookies[access]
    assert jwt.decode_token(token, expected_type="access").sid not in (None, sid)
    logged_out = await raw_client.post(
        "/api/auth/logout", headers={"X-CSRF-Token": current.cookies[settings.cookie_name_csrf]}
    )
    assert logged_out.status_code == 200
    for value, status in [(token, 401), (upgraded_access, 200)]:
        me = await raw_client.get("/api/auth/me", headers={"Authorization": f"Bearer {value}"})
        assert me.status_code == status
