from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.config import settings
from app.exceptions import ExternalServiceError
from app.models.account_mail import AccountMailSetting
from app.services import account_mail_delivery
from tests.conftest import register_session
from tests.sqlite_test_engine import TestSession

_ENDPOINT = "/api/system/account-mail"


async def test_operator_can_activate_a_received_candidate_and_keep_active_on_failure(
    raw_client, monkeypatch
):
    monkeypatch.setattr(settings, "account_mail_test_recipient", "test@example.net")
    monkeypatch.setattr(settings, "account_public_origin", "https://moldy.example.com")
    sent = []

    async def send(message, *, sender, api_key):
        if api_key == "re_bad_test":
            raise ExternalServiceError("test_send_failed", "시험 발송 실패")
        sent.append((message, sender, api_key))

    monkeypatch.setattr(account_mail_delivery, "deliver", send)
    operator = await register_session(
        raw_client, email="operator@example.com", display_name="운영자", super_first=True
    )
    headers = operator.headers()
    candidate = {"api_key": "re_test_private", "sender": "Moldy <noreply@example.com>"}
    assert (await raw_client.put(f"{_ENDPOINT}/candidate", json=candidate)).status_code == 403
    saved = await raw_client.put(f"{_ENDPOINT}/candidate", json=candidate, headers=headers)
    assert saved.status_code == 200, saved.text
    assert candidate["api_key"] not in saved.text
    async with TestSession() as db:
        row = (await db.scalars(select(AccountMailSetting))).one()
        assert row.active is None
        assert row.candidate and candidate["api_key"] not in row.candidate
    tested = await raw_client.post(f"{_ENDPOINT}/test", headers=headers)
    assert tested.status_code == 200, tested.text
    assert tested.json()["status"] == "accepted"
    mail, sender, key = sent[0]
    assert (mail.recipient, sender, key) == (
        settings.account_mail_test_recipient,
        candidate["sender"],
        candidate["api_key"],
    )
    receipt = mail.text.splitlines()[-1]
    assert receipt not in tested.text
    rejected = await raw_client.post(
        f"{_ENDPOINT}/activate", json={"receipt": "wrong-value"}, headers=headers
    )
    assert rejected.status_code == 409
    activated = await raw_client.post(
        f"{_ENDPOINT}/activate", json={"receipt": receipt}, headers=headers
    )
    assert activated.status_code == 200, activated.text
    assert activated.json()["active_from"] == candidate["sender"]
    assert activated.json()["candidate_from"] is None

    replacement = {"api_key": "re_bad_test", "sender": "replacement@example.net"}
    saved = await raw_client.put(f"{_ENDPOINT}/candidate", json=replacement, headers=headers)
    assert saved.json()["active_from"] == candidate["sender"]
    assert (await raw_client.post(f"{_ENDPOINT}/test", headers=headers)).status_code == 409
    async with TestSession() as db:
        row = (await db.scalars(select(AccountMailSetting))).one()
        row.tested_at = datetime.now(UTC) - timedelta(minutes=2)
        await db.commit()
    assert (await raw_client.post(f"{_ENDPOINT}/test", headers=headers)).status_code == 502
    status = await raw_client.get(_ENDPOINT)
    assert status.json()["active_from"] == candidate["sender"]
    assert status.json()["status"] == "failed"
    member = await register_session(
        raw_client, email="member@example.com", display_name="일반 사용자"
    )
    assert (await raw_client.get(_ENDPOINT)).status_code == 403
    refused = await raw_client.delete(_ENDPOINT, headers=member.headers())
    assert refused.status_code == 403
    operator.apply(raw_client)
    disabled = await raw_client.delete(_ENDPOINT, headers=headers)
    assert disabled.status_code == 200
    assert disabled.json()["active_from"] is None


async def test_explicit_local_bootstrap_respects_disable_and_key_rotation(monkeypatch):
    from pydantic import SecretStr

    from app.security import cipher, key_provider
    from app.services import account_mail

    original = "1" * 64
    rotated = "2" * 64
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "encryption_keys", original)
    monkeypatch.setattr(settings, "account_mail_bootstrap", True)
    monkeypatch.setattr(settings, "resend_from", "noreply@example.com")
    monkeypatch.setattr(settings, "resend_api_key", SecretStr("re_local_key"))
    key_provider.reset_cache()
    try:
        async with TestSession() as db:
            await account_mail.bootstrap(db)
            row = await account_mail.locked_setting(db)
            assert row.candidate is not None and row.active is None
            old_id = row.candidate_key_id
            row.active, row.active_key_id = row.candidate, row.candidate_key_id
            await db.commit()

            monkeypatch.setattr(settings, "encryption_keys", f"{rotated},{original}")
            key_provider.reset_cache()
            await account_mail.rotate_settings(db)
            assert row.candidate_key_id == row.active_key_id != old_id
            active = [key_provider.get_active_key()]
            candidate, active_key = row.candidate, row.active
            assert candidate is not None and active_key is not None
            assert cipher.decrypt(candidate, active) == "re_local_key"
            assert cipher.decrypt(active_key, active) == "re_local_key"

            row.active = None
            account_mail.clear_candidate(row, "disabled")
            await db.commit()
            await account_mail.bootstrap(db)
            assert row.candidate is None and row.test_state == "disabled"
    finally:
        key_provider.reset_cache()
