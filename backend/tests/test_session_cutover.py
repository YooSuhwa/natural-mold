from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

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
    ("environment", "cutover", "expected"),
    [("dev", None, 0), ("production", None, None), ("production", 0, 0), ("dev", 123, 123)],
)
def test_installation_preserves_explicit_sid_rollout(
    monkeypatch: pytest.MonkeyPatch, environment: str, cutover: int | None, expected: int | None
) -> None:
    monkeypatch.setattr(settings, "app_env", environment)
    monkeypatch.setattr(settings, "auth_sid_cutover_at", cutover)
    assert jwt.session_cutover() == expected
    assert jwt.issue_session_ids() is (expected is not None)
