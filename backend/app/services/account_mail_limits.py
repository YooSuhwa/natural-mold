from datetime import UTC, datetime, timedelta
from hashlib import sha256

from sqlalchemy import DateTime, bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import AppError

_INCREMENT = text("""
    INSERT INTO account_mail_limits (bucket, expires_at, count) VALUES (:bucket, :expires_at, 1)
    ON CONFLICT (bucket) DO UPDATE SET
      count = CASE WHEN account_mail_limits.expires_at <= :now
                   THEN 1 ELSE account_mail_limits.count + 1 END,
      expires_at = CASE WHEN account_mail_limits.expires_at <= :now
                        THEN excluded.expires_at ELSE account_mail_limits.expires_at END
    WHERE account_mail_limits.expires_at <= :now OR account_mail_limits.count < :max_count
    RETURNING count
""").bindparams(
    bindparam("expires_at", type_=DateTime(timezone=True)),
    bindparam("now", type_=DateTime(timezone=True)),
)


async def charge(
    db: AsyncSession, *, purpose: str, email: str, ip: str | None, max_email: int, max_ip: int
) -> None:
    now = datetime.now(UTC)
    expires_at = now + timedelta(hours=1)
    scopes = [("email", email, max_email)]
    if ip:
        scopes.append(("ip", ip, max_ip))
    for scope, subject, limit in scopes:
        digest = sha256(subject.encode()).hexdigest()
        result = await db.execute(
            _INCREMENT,
            {
                "bucket": f"{purpose}:{scope}:{digest}",
                "now": now,
                "expires_at": expires_at,
                "max_count": limit,
            },
        )
        if result.scalar_one_or_none() is None:
            raise AppError(
                "account_mail_rate_limited", "요청이 너무 많아요. 잠시 뒤 다시 시도해 주세요.", 429
            )
