from datetime import UTC, datetime, timedelta
from hmac import compare_digest, digest
from secrets import randbelow
from uuid import UUID, uuid5

from anyio.to_thread import run_sync
from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.password import verify_password
from app.config import settings
from app.dependencies import CurrentUser
from app.exceptions import AppError, ConflictError
from app.models.user import User
from app.security.key_provider import get_active_key, get_keys
from app.services import account_mail_limits, account_mail_outbox, audit_service

_VALIDITY = timedelta(minutes=10)
_INTERVAL = timedelta(minutes=1)


def _digest(key: bytes, user: User, code: str) -> str:
    message = (
        b"moldy/verify-existing/v1\x00" + user.id.bytes + user.email.encode() + b":" + code.encode()
    )
    return digest(key, message, "sha256").hex()


def _matches(user: User, code: str) -> bool:
    expected = user.email_verify_token
    return expected is not None and any(
        compare_digest(expected, _digest(key.raw, user, code)) for key in get_keys()
    )


def _source(user_id: UUID) -> UUID:
    return uuid5(user_id, "account-email-verification")


async def _lock_account(db: AsyncSession, actor: CurrentUser) -> User:
    user = await db.scalar(
        select(User)
        .where(User.id == actor.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if user is None or not user.is_active or user.session_version != actor.session_version:
        raise AppError("not_authenticated", "다시 로그인해 주세요.", 401)
    if user.email_verified_at is not None or not user.hashed_password:
        raise ConflictError(
            "email_verification_unavailable", "이 계정은 이메일 확인을 시작할 수 없어요."
        )
    return user


async def request_code(
    db: AsyncSession, actor: CurrentUser, password: str, request: Request
) -> tuple[datetime, datetime]:
    if settings.account_mail_issuance_paused:
        raise ConflictError("account_mail_unavailable", "메일 발송을 잠시 쉬고 있어요.")
    user = await _lock_account(db, actor)
    await account_mail_limits.charge(
        db,
        purpose="verify-send",
        email=user.email,
        ip=request.client.host if request.client else None,
        max_email=5,
        max_ip=20,
    )
    if not await run_sync(verify_password, password, user.hashed_password):
        await db.commit()
        raise AppError("invalid_password", "현재 비밀번호를 확인해 주세요.", 422)

    now = datetime.now(UTC)
    previous = user.email_verify_expires_at
    if previous and now - (previous.replace(tzinfo=UTC) - _VALIDITY) < _INTERVAL:
        raise AppError("email_verification_wait", "잠시 후 새 코드를 받을 수 있어요.", 429)
    code = f"{randbelow(1000000):06d}"
    while _matches(user, code):
        code = f"{randbelow(1000000):06d}"
    expires = now + _VALIDITY
    user.email_verify_token = _digest(get_active_key().raw, user, code)
    user.email_verify_expires_at = expires
    user.email_verify_attempts = 0
    source_id = _source(user.id)
    await account_mail_outbox.cancel_messages(db, source_id)
    await account_mail_outbox.queue_message(
        db,
        source_id=source_id,
        recipient=user.email,
        subject="[몰디] 계정 이메일 확인",
        message=(
            f"계정 설정에서 아래 인증 코드를 입력해 주세요.\n\n{code}\n\n코드는 10분간 유효합니다."
        ),
        expires_at=expires,
    )
    await db.commit()
    return expires, now + _INTERVAL


async def confirm_code(db: AsyncSession, actor: CurrentUser, code: str, request: Request) -> None:
    user = await _lock_account(db, actor)
    now = datetime.now(UTC)
    expires = user.email_verify_expires_at
    if expires is None or expires.replace(tzinfo=UTC) <= now or user.email_verify_attempts >= 5:
        raise ConflictError(
            "email_verification_expired", "이 코드를 사용할 수 없어요. 새 코드를 받아 주세요."
        )
    await account_mail_limits.charge(
        db,
        purpose="verify-confirm",
        email=user.email,
        ip=request.client.host if request.client else None,
        max_email=20,
        max_ip=100,
    )
    if not code.isascii() or not code.isdigit() or not _matches(user, code):
        user.email_verify_attempts += 1
        await db.commit()
        raise AppError("email_verification_incorrect", "메일의 인증 코드를 확인해 주세요.", 422)
    user.email_verified_at = now
    user.email_verify_token = None
    user.email_verify_expires_at = None
    user.email_verify_attempts = 0
    await account_mail_outbox.cancel_messages(db, _source(user.id))
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=user.id,
        owner_user_id=user.id,
        target_type="user",
        target_id=user.id,
        action="auth.email_verified",
        outcome="success",
        request=request,
    )
    await db.commit()
