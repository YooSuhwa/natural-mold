import re
from datetime import UTC, datetime, timedelta
from email.headerregistry import Address
from hashlib import sha256
from secrets import compare_digest, token_urlsafe
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import EmailStr, TypeAdapter
from pydantic import ValidationError as SchemaError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.exceptions import ConflictError, ValidationError
from app.models.account_mail import AccountMailSetting
from app.schemas.account_mail import AccountMailView
from app.security import cipher
from app.security.account_secrets import open_account_secret
from app.security.key_provider import get_active_key
from app.services.account_mail_delivery import AccountEmail

_EMAIL = TypeAdapter(EmailStr)
_TEST_INTERVAL = timedelta(seconds=60)
_TEST_VALIDITY = timedelta(minutes=15)


def _sender(value: str) -> str:
    value = value.strip()
    try:
        if not value or len(value) > 320 or "\r" in value or "\n" in value:
            raise ValueError
        name, sep, tail = value.rpartition("<")
        if sep and not tail.endswith(">"):
            raise ValueError
        email = _EMAIL.validate_python(tail[:-1] if sep else value)
        return str(Address(display_name=name.strip() if sep else "", addr_spec=email))
    except (ValueError, SchemaError):
        raise ValidationError(
            "invalid_account_mail_from", "올바른 발신 주소를 입력해 주세요."
        ) from None


def public_origin() -> str:
    value = settings.account_public_origin.strip().rstrip("/")
    try:
        origin = urlsplit(value)
        is_https = origin.scheme == "https"
        is_local = settings.app_env != "production" and origin.hostname in {
            "localhost",
            "127.0.0.1",
        }
        if (
            (is_https or origin.scheme == "http" and is_local)
            and origin.hostname
            and not origin.username
            and not origin.password
            and not (origin.path or origin.query or origin.fragment)
        ):
            return value
    except ValueError:
        pass
    raise ConflictError(
        "account_mail_origin_unset", "배포 설정에서 메일 링크 주소를 확인해 주세요."
    )


def test_recipient() -> str:
    try:
        return _EMAIL.validate_python(settings.account_mail_test_recipient)
    except SchemaError:
        raise ConflictError(
            "account_mail_recipient_unset", "시험 수신 주소를 먼저 설정해 주세요."
        ) from None


def setting_view(row: AccountMailSetting | None) -> AccountMailView:
    return AccountMailView(
        active_from=row.active_from if row else None,
        candidate_from=row.candidate_from if row else None,
        status=(row.test_state if row else None) or "unset",
        tested_at=row.tested_at if row else None,
        test_recipient=settings.account_mail_test_recipient or None,
    )


async def read_setting(db: AsyncSession) -> AccountMailView:
    return setting_view(await db.get(AccountMailSetting, 1))


async def locked_setting(db: AsyncSession) -> AccountMailSetting:
    await db.execute(
        text("INSERT INTO account_mail_settings (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
    )
    return (await db.execute(select(AccountMailSetting).with_for_update())).scalar_one()


def set_candidate(row: AccountMailSetting, *, sender: str, api_key: str) -> None:
    normalized = _sender(sender)
    local = settings.app_env != "production" and settings.account_mail_local_smtp_port
    if not re.fullmatch(r"re_[A-Za-z0-9_-]{1,253}", api_key) and not (
        local and api_key == "local-test"
    ):
        raise ValidationError("invalid_account_mail_key", "올바른 발송 키를 입력해 주세요.")
    key = get_active_key()
    row.candidate_from = normalized
    row.candidate = cipher.encrypt(api_key, key)
    row.candidate_key_id = key.key_id
    row.test_digest = None
    row.test_state = "saved"


async def bootstrap(db: AsyncSession) -> None:
    if settings.app_env == "production" or not settings.account_mail_bootstrap:
        return
    row = await locked_setting(db)
    if row.active or row.test_state is not None:
        return
    api_key = settings.resend_api_key.get_secret_value()
    if settings.account_mail_local_smtp_port:
        api_key = "local-test"
    set_candidate(row, sender=settings.resend_from, api_key=api_key)


def prepare_test(row: AccountMailSetting) -> tuple[AccountEmail, str, str, str]:
    recipient = test_recipient()
    if not row.candidate or not row.candidate_from:
        raise ConflictError("account_mail_candidate_unset", "발송 설정을 먼저 저장해 주세요.")
    now = datetime.now(UTC)
    if row.tested_at and now - row.tested_at.replace(tzinfo=UTC) < _TEST_INTERVAL:
        raise ConflictError("account_mail_test_wait", "1분 뒤에 시험 메일을 다시 보낼 수 있습니다.")
    token = token_urlsafe(24)
    digest = sha256(token.encode()).hexdigest()
    api_key = open_account_secret(row.candidate)
    row.tested_at = now
    row.test_digest = digest
    row.test_state = "sending"
    mail = AccountEmail(
        recipient,
        "[몰디] 계정 메일 발송 설정 확인",
        f"관리자 화면의 확인값 입력란에 아래 값을 붙여넣어 주세요.\n\n{token}",
        str(uuid4()),
    )
    return mail, row.candidate_from, api_key, digest


def activate(row: AccountMailSetting, token: str) -> None:
    public_origin()
    digest = sha256(token.strip().encode()).hexdigest()
    if (
        row.test_state != "accepted"
        or not row.test_digest
        or not row.tested_at
        or datetime.now(UTC) - row.tested_at.replace(tzinfo=UTC) >= _TEST_VALIDITY
        or not compare_digest(digest, row.test_digest)
    ):
        raise ConflictError("invalid_account_mail_receipt", "시험 메일의 확인값을 확인해 주세요.")
    row.active, row.active_from = row.candidate, row.candidate_from
    row.active_key_id = row.candidate_key_id
    clear_candidate(row, "confirmed")


def clear_candidate(row: AccountMailSetting, state: str) -> None:
    row.candidate = row.candidate_from = row.candidate_key_id = row.test_digest = None
    row.test_state = state


async def rotate_settings(db: AsyncSession) -> None:
    row = (await db.scalars(select(AccountMailSetting).with_for_update())).one_or_none()
    if row is None:
        return
    key = get_active_key()
    if row.candidate and row.candidate_key_id != key.key_id:
        row.candidate = cipher.encrypt(open_account_secret(row.candidate), key)
        row.candidate_key_id = key.key_id
    if row.active and row.active_key_id != key.key_id:
        row.active = cipher.encrypt(open_account_secret(row.active), key)
        row.active_key_id = key.key_id
