from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select

from app.config import settings
from app.models.account_signup import SignupChallenge
from app.models.user import User
from app.services import account_mail, account_mail_delivery, account_mail_outbox, account_signup
from tests.sqlite_test_engine import TestSession

_REGISTER = "/api/auth/register"
_PASSWORD = "테스트비밀번호" * 8 + "A"
_ACCOUNT = {"email": "signup@example.com", "password": _PASSWORD, "display_name": "몰디 사용자"}


async def _prepare_mail(monkeypatch):
    monkeypatch.setattr(settings, "account_mail_signup_enabled", True)
    monkeypatch.setattr(settings, "account_public_origin", "https://moldy.example.com")
    async with TestSession() as db, db.begin():
        row = await account_mail.locked_setting(db)
        account_mail.set_candidate(row, sender="noreply@example.com", api_key="re_test_signup")
        row.active, row.active_from = row.candidate, row.candidate_from


async def test_signup_issues_no_account_before_code_and_never_grants_super_user(
    raw_client, monkeypatch
):
    await _prepare_mail(monkeypatch)
    monkeypatch.setattr(settings, "allow_first_user_as_admin", True)
    monkeypatch.setattr(account_signup, "randbelow", lambda _: 12345)
    received = []

    async def capture_message(message, **_):
        received.append(message)

    monkeypatch.setattr(account_mail_delivery, "deliver", capture_message)

    start = await raw_client.post(_REGISTER, json=_ACCOUNT)
    assert start.status_code == 202, start.text
    challenge = start.json()["challenge_id"]
    assert not start.cookies
    assert "012345" not in start.text
    async with TestSession() as db:
        assert await db.scalar(select(func.count()).select_from(User)) == 0
        pending = await db.get(SignupChallenge, UUID(challenge))
        assert pending is not None
        assert _PASSWORD not in pending.encrypted_profile and "012345" not in pending.code_digest

    login = await raw_client.post(
        "/api/auth/login", json={"email": _ACCOUNT["email"], "password": _PASSWORD}
    )
    assert login.status_code == 401
    assert await account_mail_outbox.dispatch_once(TestSession)
    assert received[0].recipient == _ACCOUNT["email"]
    code = received[0].text.splitlines()[2]
    assert code == "012345"
    confirmed = await raw_client.post(
        f"{_REGISTER}/confirm", json={"challenge_id": challenge, "code": code}
    )
    assert confirmed.status_code == 201, confirmed.text
    assert confirmed.json()["user"]["is_super_user"] is False
    assert settings.cookie_name_access in confirmed.cookies
    async with TestSession() as db:
        user = await db.scalar(select(User))
        assert user is not None and user.email_verified_at is not None
    replay = await raw_client.post(
        f"{_REGISTER}/confirm", json={"challenge_id": challenge, "code": code}
    )
    assert replay.status_code == 409
    wrong = await raw_client.post(
        "/api/auth/login", json={"email": _ACCOUNT["email"], "password": _PASSWORD[:-1] + "B"}
    )
    assert wrong.status_code == 401


async def test_resend_cancels_old_message_and_invalidates_previous_code(raw_client, monkeypatch):
    await _prepare_mail(monkeypatch)
    codes = iter([12345, 23456])
    monkeypatch.setattr(account_signup, "randbelow", lambda _: next(codes))
    received = []

    async def capture_message(message, **_):
        received.append(message)

    monkeypatch.setattr(account_mail_delivery, "deliver", capture_message)
    start = await raw_client.post(_REGISTER, json=_ACCOUNT)
    assert start.status_code == 202, start.text
    challenge = {"challenge_id": start.json()["challenge_id"]}
    assert (await raw_client.post(f"{_REGISTER}/resend", json=challenge)).status_code == 429

    async with TestSession() as db, db.begin():
        row = await db.get(SignupChallenge, UUID(challenge["challenge_id"]))
        assert row is not None
        row.resend_after = datetime.now(UTC) - timedelta(seconds=1)
    resent = await raw_client.post(f"{_REGISTER}/resend", json=challenge)
    assert resent.status_code == 202, resent.text
    assert resent.json()["challenge_id"] == challenge["challenge_id"]
    assert await account_mail_outbox.dispatch_once(TestSession)
    assert not await account_mail_outbox.dispatch_once(TestSession)
    assert received[0].text.splitlines()[2] == "023456"

    for _ in range(5):
        result = await raw_client.post(f"{_REGISTER}/confirm", json={**challenge, "code": "012345"})
        assert result.status_code == 422
        assert result.json()["error"]["code"] == "signup_code_incorrect"
    result = await raw_client.post(f"{_REGISTER}/confirm", json={**challenge, "code": "023456"})
    assert result.status_code == 409
    assert result.json()["error"]["code"] == "signup_code_expired"


async def test_production_signup_cannot_fall_back_when_mail_is_unavailable(raw_client, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "account_mail_signup_enabled", False)
    result = await raw_client.post(_REGISTER, json=_ACCOUNT)
    assert result.status_code == 409, result.text
    assert result.json()["error"]["code"] == "account_mail_unavailable"
    assert not result.cookies
    async with TestSession() as db:
        assert await db.scalar(select(func.count()).select_from(User)) == 0
        assert await db.scalar(select(func.count()).select_from(SignupChallenge)) == 0


@pytest.mark.parametrize(
    ("expired_field", "error_code"),
    [
        ("code_expires_at", "signup_code_expired"),
        ("expires_at", "signup_challenge_expired"),
    ],
)
async def test_pausing_issuance_preserves_only_unexpired_signup_codes(
    raw_client, monkeypatch, expired_field, error_code
):
    await _prepare_mail(monkeypatch)
    monkeypatch.setattr(account_signup, "randbelow", lambda _: 12345)
    expired = await raw_client.post(_REGISTER, json=_ACCOUNT)
    active = await raw_client.post(
        _REGISTER, json={**_ACCOUNT, "email": "another-signup@example.com"}
    )
    assert expired.status_code == active.status_code == 202
    expired_id = expired.json()["challenge_id"]
    async with TestSession() as db, db.begin():
        row = await db.get(SignupChallenge, UUID(expired_id))
        assert row is not None
        setattr(row, expired_field, datetime.now(UTC) - timedelta(seconds=1))

    monkeypatch.setattr(settings, "account_mail_issuance_paused", True)
    blocked = await raw_client.post(_REGISTER, json=_ACCOUNT)
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "account_mail_unavailable"
    stale = await raw_client.post(
        f"{_REGISTER}/confirm", json={"challenge_id": expired_id, "code": "012345"}
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == error_code
    current = await raw_client.post(
        f"{_REGISTER}/confirm",
        json={"challenge_id": active.json()["challenge_id"], "code": "012345"},
    )
    assert current.status_code == 201
