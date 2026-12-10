from datetime import UTC, datetime

from sqlalchemy import select

from app.config import settings
from app.models.user import User
from app.services import account_mail, account_mail_delivery, account_mail_outbox
from tests.conftest import register_session
from tests.sqlite_test_engine import TestSession

_REQUEST = "/api/auth/password-reset/request"
_CONFIRM = "/api/auth/password-reset/confirm"
_EMAIL = "member@example.com"
_PASSWORD = "original account password"
_REPLACEMENT = "새 비밀번호" * 10 + " X"


async def test_password_reset_rejects_every_old_session_without_revoking_new_sessions(
    raw_client, monkeypatch
):
    monkeypatch.setattr(settings, "account_public_origin", "https://moldy.example.com")
    first = await register_session(
        raw_client, email=_EMAIL, password=_PASSWORD, display_name="몰디 사용자"
    )
    async with TestSession() as db, db.begin():
        mail = await account_mail.locked_setting(db)
        account_mail.set_candidate(mail, sender="noreply@example.com", api_key="re_reset_test")
        mail.active, mail.active_from = mail.candidate, mail.candidate_from
        user = (await db.scalars(select(User))).one()
        user.email_verified_at = datetime.now(UTC)

    login = await raw_client.post("/api/auth/login", json={"email": _EMAIL, "password": _PASSWORD})
    assert login.status_code == 200
    second = dict(login.cookies)
    old_bearer = first.cookies[settings.cookie_name_access]
    for cookies in (first.cookies, second):
        raw_client.cookies.clear()
        raw_client.cookies.update(cookies)
        assert (await raw_client.get("/api/auth/me")).status_code == 200

    received = []

    async def capture_message(message, **_):
        received.append(message)

    monkeypatch.setattr(account_mail_delivery, "deliver", capture_message)
    raw_client.cookies.clear()
    queued = await raw_client.post(_REQUEST, json={"email": _EMAIL})
    unknown = await raw_client.post(_REQUEST, json={"email": "missing@example.com"})
    assert queued.status_code == unknown.status_code == 202
    assert queued.content == unknown.content == b""
    assert await account_mail_outbox.dispatch_once(TestSession)
    assert not await account_mail_outbox.dispatch_once(TestSession)
    assert [mail.recipient for mail in received] == [_EMAIL]
    link = received[0].text.splitlines()[2]
    assert link.startswith("https://moldy.example.com/reset-password#")
    token = link.split("#", 1)[1]

    async with TestSession() as db:
        user = (await db.scalars(select(User))).one()
        assert user.password_reset_token is not None and user.password_reset_token != token

    body = {"token": token, "password": _REPLACEMENT}
    reset = await raw_client.post(_CONFIRM, json=body)
    assert reset.status_code == 204, reset.text
    assert (await raw_client.post(_CONFIRM, json=body)).status_code == 409
    for cookies in (first.cookies, second):
        raw_client.cookies.clear()
        raw_client.cookies.update(cookies)
        assert (await raw_client.get("/api/auth/me")).status_code == 401
        assert (await raw_client.post("/api/auth/refresh")).status_code == 401
    raw_client.cookies.clear()
    me = await raw_client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_bearer}"})
    assert me.status_code == 401
    wrong = await raw_client.post("/api/auth/login", json={"email": _EMAIL, "password": _PASSWORD})
    assert wrong.status_code == 401
    new = await raw_client.post("/api/auth/login", json={"email": _EMAIL, "password": _REPLACEMENT})
    assert new.status_code == 200
    fresh_cookies = dict(new.cookies)
    first.apply(raw_client)
    assert (await raw_client.post("/api/auth/refresh")).status_code == 401
    raw_client.cookies.clear()
    raw_client.cookies.update(fresh_cookies)
    assert (await raw_client.post("/api/auth/refresh")).status_code == 200


async def test_shell_can_audit_manual_recovery_for_an_unverified_local_account(
    raw_client, monkeypatch
):
    import pytest

    from app.exceptions import AppError
    from app.services.account_password_reset import issue_support_reset

    monkeypatch.setattr(settings, "account_public_origin", "https://moldy.example.com")
    await register_session(
        raw_client, email="operator@example.com", display_name="운영자", super_first=True
    )
    await register_session(raw_client, email=_EMAIL, password=_PASSWORD, display_name="몰디 사용자")
    async with TestSession() as db:
        with pytest.raises(AppError) as error:
            await issue_support_reset(
                db, operator_email=_EMAIL, account_email=_EMAIL, ticket="MOLDY-1"
            )
        assert error.value.code == "support_operator_required"
    async with TestSession() as db:
        link = await issue_support_reset(
            db, operator_email="operator@example.com", account_email=_EMAIL, ticket="MOLDY-2"
        )
    raw_client.cookies.clear()
    confirmed = await raw_client.post(
        _CONFIRM, json={"token": link.split("#", 1)[1], "password": _REPLACEMENT}
    )
    assert confirmed.status_code == 204, confirmed.text
    async with TestSession() as db:
        user = await db.scalar(select(User).where(User.email == _EMAIL))
        assert user is not None and user.email_verified_at is None and user.session_version == 1
