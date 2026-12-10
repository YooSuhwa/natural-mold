from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe

from anyio.to_thread import run_sync
from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.password import hash_password
from app.auth.sso.session_gate import PASSWORD, evaluate
from app.config import settings
from app.exceptions import AppError, ConflictError
from app.models.account_mail import AccountMailSetting
from app.models.user import User
from app.services import account_mail, account_mail_limits, account_mail_outbox, audit_service
from app.services.auth_service import revoke_all_refresh_tokens
from app.services.user_service import get_by_email

_VALIDITY = timedelta(minutes=30)
_INTERVAL = timedelta(minutes=1)


def _digest(token: str) -> str:
    return sha256(("moldy/password-reset/v1:" + token).encode()).hexdigest()


async def _can_reset(db: AsyncSession, user: User | None, *, require_verified: bool = True) -> bool:
    return (
        user is not None
        and user.is_active
        and user.hashed_password is not None
        and (not require_verified or user.email_verified_at is not None)
        and not (await evaluate(db, user.id, PASSWORD)).blocked
    )


async def request_reset(db: AsyncSession, email: str, request: Request) -> None:
    setting = await db.get(AccountMailSetting, 1)
    if settings.account_mail_issuance_paused or setting is None or not setting.active:
        raise ConflictError("account_mail_unavailable", "메일 발송을 잠시 쉬고 있어요.")
    origin = account_mail.public_origin()
    try:
        await account_mail_limits.charge(
            db,
            purpose="reset-request",
            email=email.strip().lower(),
            ip=request.client.host if request.client else None,
            max_email=5,
            max_ip=20,
        )
    except AppError as error:
        if error.status != 429:
            raise
        await db.rollback()
        return

    user = await get_by_email(db, email, lock_for_update=True)
    now = datetime.now(UTC)
    if user is not None and await _can_reset(db, user):
        previous = user.password_reset_expires_at
        if previous is None or now - (previous.replace(tzinfo=UTC) - _VALIDITY) >= _INTERVAL:
            token = "ar_" + token_urlsafe(32)
            expires_at = now + _VALIDITY
            user.password_reset_token = _digest(token)
            user.password_reset_expires_at = expires_at
            await account_mail_outbox.cancel_messages(db, user.id)
            link = f"{origin}/reset-password#{token}"
            await account_mail_outbox.queue_message(
                db,
                source_id=user.id,
                recipient=user.email,
                subject="[몰디] 비밀번호 재설정",
                message=(
                    "아래 주소를 열어 새 비밀번호를 설정해 주세요. 링크는 30분간 유효합니다.\n\n"
                    f"{link}\n\n재설정을 요청하지 않았다면 이 메일을 무시해 주세요."
                ),
                expires_at=expires_at,
            )
    await db.commit()


async def issue_support_reset(
    db: AsyncSession, *, operator_email: str, account_email: str, ticket: str
) -> str:
    origin = account_mail.public_origin()
    operator = await get_by_email(db, operator_email)
    if operator is None or not operator.is_active or not operator.is_super_user:
        raise AppError("support_operator_required", "활성 플랫폼 운영자가 필요합니다.", 403)

    user = await get_by_email(db, account_email, lock_for_update=True)
    if (
        user is None
        or user.id == operator.id
        or user.email_verified_at is not None
        or not await _can_reset(db, user, require_verified=False)
    ):
        raise ConflictError(
            "support_recovery_unavailable", "이 계정에 복구 링크를 발급할 수 없습니다."
        )

    token = "sr_" + token_urlsafe(32)
    user.password_reset_token = _digest(token)
    user.password_reset_expires_at = datetime.now(UTC) + _VALIDITY
    await account_mail_outbox.cancel_messages(db, user.id)
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=operator.id,
        owner_user_id=user.id,
        action="auth.support_recovery",
        target_type="user",
        target_id=user.id,
        outcome="success",
        metadata={"ticket": ticket},
    )
    await db.commit()
    return f"{origin}/reset-password#{token}"


async def confirm_reset(db: AsyncSession, token: str, password: str, request: Request) -> None:
    user = await db.scalar(
        select(User)
        .where(User.password_reset_token == _digest(token))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    now = datetime.now(UTC)
    if (
        user is None
        or user.password_reset_expires_at is None
        or user.password_reset_expires_at.replace(tzinfo=UTC) <= now
        or not await _can_reset(db, user, require_verified=not token.startswith("sr_"))
    ):
        raise ConflictError(
            "password_reset_invalid", "이 링크를 사용할 수 없어요. 새 링크를 받아 주세요."
        )

    user.hashed_password = await run_sync(hash_password, password)
    user.session_version += 1
    user.password_reset_token = None
    user.password_reset_expires_at = None
    user.failed_login_attempts = 0
    user.locked_until = None
    await revoke_all_refresh_tokens(db, user.id)
    await account_mail_outbox.cancel_messages(db, user.id)
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=user.id,
        owner_user_id=user.id,
        target_type="user",
        target_id=user.id,
        action="auth.password_reset",
        outcome="success",
        request=request,
    )
    await db.commit()
