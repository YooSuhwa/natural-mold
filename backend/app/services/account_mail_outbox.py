import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import platform_sessions
from app.exceptions import ConflictError, ExternalServiceError
from app.models.account_mail import AccountMailSetting
from app.models.account_mail_outbox import AccountMailOutbox
from app.models.account_signup import AccountMailLimit, SignupChallenge
from app.security import cipher
from app.security.account_secrets import open_account_secret
from app.security.key_provider import get_active_key
from app.services import account_mail, account_mail_delivery
from app.services.account_mail_delivery import AccountEmail

logger = logging.getLogger(__name__)
_MAX_ATTEMPTS = 3
_LEASE = timedelta(seconds=30)
_SessionFactory = Callable[[], AsyncSession]


async def queue_message(
    db: AsyncSession,
    *,
    source_id: UUID,
    recipient: str,
    subject: str,
    message: str,
    expires_at: datetime,
) -> None:
    setting = await db.get(AccountMailSetting, 1)
    if setting is None or not setting.active or not setting.active_from:
        raise ConflictError(
            "account_mail_unavailable", "메일 발송을 준비 중입니다. 나중에 다시 시도해 주세요."
        )
    account_mail.public_origin()
    key = get_active_key()
    payload = json.dumps(
        {"to": recipient, "subject": subject, "text": message, "from": setting.active_from},
        ensure_ascii=False,
    )
    db.add(
        AccountMailOutbox(
            id=uuid4(),
            source_id=source_id,
            expires_at=expires_at,
            due_at=datetime.now(UTC),
            encrypted_message=cipher.encrypt(payload, key),
            key_id=key.key_id,
        )
    )


async def cancel_messages(db: AsyncSession, source_id: UUID) -> None:
    await db.execute(delete(AccountMailOutbox).where(AccountMailOutbox.source_id == source_id))


async def dispatch_once(sessions: _SessionFactory) -> bool:
    now = datetime.now(UTC)
    async with sessions() as db, db.begin():
        await db.execute(delete(SignupChallenge).where(SignupChallenge.expires_at <= now))
        await db.execute(delete(AccountMailLimit).where(AccountMailLimit.expires_at <= now))
        await db.execute(delete(AccountMailOutbox).where(AccountMailOutbox.expires_at <= now))
        row = await db.scalar(
            select(AccountMailOutbox)
            .where(AccountMailOutbox.due_at <= now)
            .order_by(AccountMailOutbox.due_at, AccountMailOutbox.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if row is None:
            return False
        setting = await db.get(AccountMailSetting, 1)
        if setting is None or not setting.active:
            return False
        if row.attempts >= _MAX_ATTEMPTS:
            await db.delete(row)
            return True
        delivery_id, attempt = row.id, row.attempts + 1
        row.attempts = attempt
        row.due_at = now + _LEASE
        payload = json.loads(open_account_secret(row.encrypted_message))
        api_key = open_account_secret(setting.active)

    sent = False
    try:
        await account_mail_delivery.deliver(
            AccountEmail(payload["to"], payload["subject"], payload["text"], str(delivery_id)),
            sender=payload["from"],
            api_key=api_key,
        )
        sent = True
    except ExternalServiceError:
        logger.warning("Account mail delivery failed; attempt=%d", attempt)

    async with sessions() as db, db.begin():
        row = await db.get(AccountMailOutbox, delivery_id, with_for_update=True)
        if row is not None and row.attempts == attempt and (sent or attempt >= _MAX_ATTEMPTS):
            await db.delete(row)
    return True


async def rotate_outbox(db: AsyncSession, batch_size: int) -> None:
    key = get_active_key()
    rows = await db.scalars(
        select(AccountMailOutbox)
        .where(AccountMailOutbox.key_id != key.key_id)
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    )
    for row in rows:
        row.encrypted_message = cipher.encrypt(open_account_secret(row.encrypted_message), key)
        row.key_id = key.key_id


async def _delivery_loop() -> None:
    sessions = platform_sessions("auth.account_mail_delivery")
    while True:
        try:
            if await dispatch_once(sessions):
                continue
        except Exception as error:
            logger.warning("Account mail queue unavailable: %s", type(error).__name__)
        await asyncio.sleep(2)


@asynccontextmanager
async def delivery_runtime() -> AsyncIterator[None]:
    worker = asyncio.create_task(_delivery_loop(), name="account-mail-outbox")
    try:
        yield
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker
