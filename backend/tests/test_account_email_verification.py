from app.config import settings
from app.services import account_mail, account_mail_delivery, account_mail_outbox
from tests.conftest import register_session
from tests.sqlite_test_engine import TestSession

_PREFIX = "/api/auth/me/email-verification"
_EMAIL = "previous-member@example.com"
_PASSWORD = "old member password"


async def test_existing_account_must_reauthenticate_before_email_verification(
    raw_client, monkeypatch
):
    monkeypatch.setattr(settings, "account_public_origin", "https://moldy.example.com")
    account = await register_session(
        raw_client, email=_EMAIL, password=_PASSWORD, display_name="기존 사용자"
    )
    headers = account.headers()
    async with TestSession() as db, db.begin():
        setting = await account_mail.locked_setting(db)
        account_mail.set_candidate(setting, sender="noreply@example.com", api_key="re_verify_test")
        setting.active, setting.active_from = setting.candidate, setting.candidate_from

    me = await raw_client.get("/api/auth/me")
    assert me.json()["email_verification_available"]
    missing_csrf = await raw_client.post(f"{_PREFIX}/request", json={"password": _PASSWORD})
    assert missing_csrf.status_code == 403
    wrong = await raw_client.post(
        f"{_PREFIX}/request", json={"password": "wrong password"}, headers=headers
    )
    assert wrong.status_code == 422
    assert not await account_mail_outbox.dispatch_once(TestSession)

    received = []

    async def capture_message(message, **_):
        received.append(message)

    monkeypatch.setattr(account_mail_delivery, "deliver", capture_message)
    sent = await raw_client.post(
        f"{_PREFIX}/request", json={"password": _PASSWORD}, headers=headers
    )
    assert sent.status_code == 202, sent.text
    assert await account_mail_outbox.dispatch_once(TestSession)
    assert [msg.recipient for msg in received] == [_EMAIL]
    code = received[0].text.splitlines()[2]
    verified = await raw_client.post(f"{_PREFIX}/confirm", json={"code": code}, headers=headers)
    assert verified.status_code == 204, verified.text
    assert (
        await raw_client.post(f"{_PREFIX}/confirm", json={"code": code}, headers=headers)
    ).status_code == 409
    assert (await raw_client.get("/api/auth/me")).json()["email_verified_at"] is not None
