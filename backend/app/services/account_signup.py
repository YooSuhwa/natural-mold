import json
from datetime import UTC, datetime, timedelta
from hmac import compare_digest, digest
from secrets import randbelow
from uuid import UUID, uuid4

from anyio.to_thread import run_sync
from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.password import hash_password
from app.auth.sso.errors import sso_error
from app.auth.sso.session_gate import PASSWORD, evaluate
from app.config import settings
from app.exceptions import AppError, ConflictError
from app.models.account_signup import SignupChallenge
from app.schemas.auth import RegisterRequest, RegistrationDetails, SignupChallengeResponse
from app.security import cipher
from app.security.account_secrets import open_account_secret
from app.security.key_provider import get_active_key, get_keys
from app.services import account_mail_limits, account_mail_outbox, user_service
from app.services.registration_policy import prepare_registration
from app.services.registration_service import Registration, complete_registration
from app.services.sso.discovery import refuse_sso_domain_signup

_ATTEMPT_VALIDITY = timedelta(minutes=30)
_CODE_VALIDITY = timedelta(minutes=10)
_RESEND_INTERVAL = timedelta(seconds=60)
_MAX_ATTEMPTS = 5


def _digest(key: bytes, challenge: UUID, code: str) -> str:
    return digest(key, b"moldy/signup/v1\x00" + challenge.bytes + code.encode(), "sha256").hex()


def _matches(row: SignupChallenge, code: str) -> bool:
    return any(
        compare_digest(_digest(key.raw, row.id, code), row.code_digest) for key in get_keys()
    )


def _issuance_allowed() -> None:
    if settings.account_mail_issuance_paused:
        raise ConflictError(
            "account_mail_unavailable", "메일 발송을 잠시 쉬고 있어요. 나중에 다시 시도해 주세요."
        )


async def _check_eligibility(db: AsyncSession, payload: RegistrationDetails) -> None:
    await refuse_sso_domain_signup(db, payload.email)
    await prepare_registration(db, payload, allow_bootstrap=False)
    if await user_service.email_exists(db, payload.email):
        raise ConflictError("email_already_exists", "이미 가입된 이메일입니다.")


async def _issue(
    db: AsyncSession, row: SignupChallenge, now: datetime, request: Request
) -> SignupChallengeResponse:
    await account_mail_limits.charge(
        db,
        purpose="signup-send",
        email=row.email,
        ip=request.client.host if request.client else None,
        max_email=5,
        max_ip=20,
    )
    code = f"{randbelow(1000000):06d}"
    while row.code_digest and _matches(row, code):
        code = f"{randbelow(1000000):06d}"
    row.code_digest = _digest(get_active_key().raw, row.id, code)
    row.attempts = 0
    row.code_expires_at = min(row.expires_at.replace(tzinfo=UTC), now + _CODE_VALIDITY)
    row.resend_after = now + _RESEND_INTERVAL
    await account_mail_outbox.cancel_messages(db, row.id)
    await account_mail_outbox.queue_message(
        db,
        source_id=row.id,
        recipient=row.email,
        subject="[몰디] 가입 인증 코드",
        message=(
            f"가입 화면에 아래 인증 코드를 입력해 주세요.\n\n{code}\n\n"
            "코드는 최대 10분간 유효합니다."
        ),
        expires_at=row.code_expires_at,
    )
    await db.commit()
    return SignupChallengeResponse(
        challenge_id=row.id, expires_at=row.code_expires_at, resend_after=row.resend_after
    )


async def start(
    db: AsyncSession, payload: RegisterRequest, request: Request
) -> SignupChallengeResponse:
    _issuance_allowed()
    await _check_eligibility(db, payload)
    now = datetime.now(UTC)
    profile = {
        "display_name": payload.profile_display_name,
        "invitation_token": (
            payload.invitation_token.get_secret_value() if payload.invitation_token else None
        ),
        "password_hash": await run_sync(hash_password, payload.password),
    }
    row = SignupChallenge(
        id=uuid4(),
        email=payload.email.strip().lower(),
        encrypted_profile=cipher.encrypt(json.dumps(profile), get_active_key()),
        expires_at=now + _ATTEMPT_VALIDITY,
    )

    with db.no_autoflush:
        db.add(row)
        return await _issue(db, row, now, request)


async def _find(db: AsyncSession, challenge_id: UUID) -> SignupChallenge:
    row = await db.scalar(
        select(SignupChallenge).where(SignupChallenge.id == challenge_id).with_for_update()
    )
    if row is None or row.expires_at.replace(tzinfo=UTC) <= datetime.now(UTC):
        raise ConflictError(
            "signup_challenge_expired", "가입 확인 시간이 끝났어요. 처음부터 다시 가입해 주세요."
        )
    return row


def _profile(row: SignupChallenge) -> tuple[RegistrationDetails, str]:
    payload = json.loads(open_account_secret(row.encrypted_profile))
    password_hash = payload.pop("password_hash")
    return RegistrationDetails(email=row.email, **payload), password_hash


async def resend(db: AsyncSession, challenge_id: UUID, request: Request) -> SignupChallengeResponse:
    _issuance_allowed()
    row = await _find(db, challenge_id)
    now = datetime.now(UTC)
    if row.resend_after.replace(tzinfo=UTC) > now:
        raise AppError("signup_resend_wait", "잠시 후 새 코드를 받을 수 있어요.", 429)
    payload, _ = _profile(row)
    await _check_eligibility(db, payload)
    return await _issue(db, row, now, request)


async def confirm(
    db: AsyncSession, challenge_id: UUID, code: str, request: Request
) -> Registration:
    row = await _find(db, challenge_id)
    now = datetime.now(UTC)
    if row.attempts >= _MAX_ATTEMPTS or row.code_expires_at.replace(tzinfo=UTC) <= now:
        raise ConflictError(
            "signup_code_expired", "이 코드를 사용할 수 없어요. 새 코드를 받아 주세요."
        )
    await account_mail_limits.charge(
        db,
        purpose="signup-confirm",
        email=row.email,
        ip=request.client.host if request.client else None,
        max_email=20,
        max_ip=100,
    )
    if not code.isascii() or not code.isdigit() or not _matches(row, code):
        row.attempts += 1
        await db.commit()
        raise AppError(
            "signup_code_incorrect", "인증 코드가 맞지 않아요. 메일의 코드를 확인해 주세요.", 422
        )
    payload, password_hash = _profile(row)
    await refuse_sso_domain_signup(db, payload.email)
    registration = await complete_registration(
        db, payload, request, password_hash=password_hash, email_verified=True
    )
    await db.flush()
    if (await evaluate(db, registration.user.id, PASSWORD)).blocked:
        raise sso_error("sso_required")
    await account_mail_outbox.cancel_messages(db, row.id)
    await db.delete(row)
    return registration
