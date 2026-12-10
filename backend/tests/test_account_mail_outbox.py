from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select

from app.config import settings
from app.exceptions import ExternalServiceError
from app.models.account_mail_outbox import AccountMailOutbox
from app.services import account_mail, account_mail_delivery, account_mail_outbox
from tests.sqlite_test_engine import TestSession


async def test_queue_dispatch_cancellation_and_retry_use_stable_delivery_text(monkeypatch):
    monkeypatch.setattr(settings, "account_public_origin", "https://moldy.example.com")
    async with TestSession() as db, db.begin():
        row = await account_mail.locked_setting(db)
        account_mail.set_candidate(row, sender="noreply@example.com", api_key="re_outbox_test")
        row.active, row.active_from = row.candidate, row.candidate_from
        now = datetime.now(UTC)
        for kind, expires_at in [
            ("cancelled", now + timedelta(minutes=5)),
            ("expired", now - timedelta(seconds=1)),
            ("valid", now + timedelta(minutes=5)),
        ]:
            source_id = uuid4()
            await account_mail_outbox.queue_message(
                db,
                source_id=source_id,
                recipient="member@example.com",
                subject=kind,
                message="Synthetic code: 012345",
                expires_at=expires_at,
            )
            if kind == "cancelled":
                await account_mail_outbox.cancel_messages(db, source_id)

    sent = []

    async def deliver(message, *, sender, api_key):
        sent.append(message)
        assert sender == "noreply@example.com"
        assert api_key == "re_outbox_test"
        if len(sent) == 1:
            raise ExternalServiceError("test_failure", "시험 발송 실패")

    monkeypatch.setattr(account_mail_delivery, "deliver", deliver)
    assert await account_mail_outbox.dispatch_once(TestSession)
    assert not await account_mail_outbox.dispatch_once(TestSession)
    async with TestSession() as db, db.begin():
        pending = (await db.scalars(select(AccountMailOutbox))).one()
        assert "012345" not in pending.encrypted_message
        pending.due_at = datetime.now(UTC) - timedelta(seconds=1)
    assert await account_mail_outbox.dispatch_once(TestSession)
    assert not await account_mail_outbox.dispatch_once(TestSession)
    assert sent[0] == sent[1]
    assert sent[1].subject == "valid" and sent[1].text.endswith("012345")
