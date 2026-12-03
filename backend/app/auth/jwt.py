"""JWT helpers — access / refresh / CSRF token creation + decode.

ADR-016 §3.1 — HS256, single backend secret. We issue three token kinds
with disjoint ``type`` claims so a CSRF token cannot be used in place of
an access token (or vice-versa). Decode validates the expected type.

The refresh token's ``jti`` is hashed (SHA-256) and stored in
``refresh_tokens.token_hash``. Verification compares the hash, so a DB
leak does not expose usable tokens.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

import jwt as pyjwt
from pydantic import BaseModel, Field

from app.config import settings

logger = logging.getLogger(__name__)

TokenType = Literal["access", "refresh", "csrf"]

# Minimum acceptable JWT_SECRET length. ``secrets.token_urlsafe(32)`` emits
# 43 base64 chars; we accept anything >= 32 so raw hex (``token_hex(16)``)
# also clears the bar. Below this an operator almost certainly typed a
# placeholder. Shared with ``app.security.production_check``.
MIN_JWT_SECRET_LEN = 32


class InvalidTokenError(Exception):
    """Raised when a JWT fails decode/verification or has the wrong type."""


class TokenPayload(BaseModel):
    """Decoded JWT payload — common shape across all three token types."""

    sub: str = Field(..., description="user id (UUID string)")
    type: TokenType
    exp: int
    iat: int
    jti: str
    is_super_user: bool = False


# ---------------------------------------------------------------------------
# Secret resolution
# ---------------------------------------------------------------------------

# Dev fallback — ephemeral key, regenerated each process restart. WARNING
# is emitted once so any production deploy without ``JWT_SECRET`` set is
# obvious in logs; tests silence via ``caplog`` filter when desired.
_warned_about_missing_secret = False
_ephemeral_secret: str | None = None


def _resolve_secret() -> str:
    global _warned_about_missing_secret, _ephemeral_secret
    secret = settings.jwt_secret
    if secret:
        return secret
    if not _warned_about_missing_secret:
        logger.warning(
            "JWT_SECRET is empty — generating an ephemeral key. Tokens "
            "issued by this process will be invalidated on restart. "
            "Set JWT_SECRET (>= 32 bytes) in .env for stable sessions."
        )
        _warned_about_missing_secret = True
    if _ephemeral_secret is None:
        _ephemeral_secret = secrets.token_urlsafe(48)
    return _ephemeral_secret


# ---------------------------------------------------------------------------
# Encoders
# ---------------------------------------------------------------------------


def _encode(payload: dict[str, object]) -> str:
    return pyjwt.encode(payload, _resolve_secret(), algorithm=settings.jwt_algorithm)


def create_org_invitation_token(invitation_id: uuid.UUID) -> str:
    """Reproduce an authorized invite link without storing its plaintext.

    A distinct purpose prefix separates this MAC from JWT/CSRF signatures.
    Acceptance verifies the stored hash and database expiry, not JWT claims.
    """
    message = b"moldy/org-invitation/v1\x00" + invitation_id.bytes
    signature = hmac.new(_resolve_secret().encode(), message, hashlib.sha256).hexdigest()
    return f"v1.{invitation_id.hex}.{signature}"


def create_tenant_invitation_token(invitation_id: uuid.UUID) -> str:
    """Reproduce a company invite using a company-specific MAC purpose."""
    message = b"moldy/tenant-invitation/v1\x00" + invitation_id.bytes
    signature = hmac.new(_resolve_secret().encode(), message, hashlib.sha256).hexdigest()
    return f"tv1.{invitation_id.hex}.{signature}"


def _now() -> datetime:
    return datetime.now(UTC)


def create_access_token(user_id: uuid.UUID, *, is_super_user: bool = False) -> str:
    now = _now()
    exp = now + timedelta(minutes=settings.access_token_expire_minutes)
    payload: dict[str, object] = {
        "sub": str(user_id),
        "type": "access",
        "is_super_user": is_super_user,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "jti": uuid.uuid4().hex,
    }
    return _encode(payload)


def create_refresh_token(user_id: uuid.UUID) -> tuple[str, str, str]:
    """Mint a refresh token.

    Returns ``(token, jti, sha256_hex)`` so the caller can persist the
    hash without re-hashing the encoded string.
    """

    now = _now()
    exp = now + timedelta(days=settings.refresh_token_expire_days)
    jti = uuid.uuid4().hex
    payload: dict[str, object] = {
        "sub": str(user_id),
        "type": "refresh",
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "jti": jti,
    }
    token = _encode(payload)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return token, jti, digest


def create_csrf_token(user_id: uuid.UUID) -> str:
    now = _now()
    exp = now + timedelta(minutes=settings.csrf_token_expire_minutes)
    payload: dict[str, object] = {
        "sub": str(user_id),
        "type": "csrf",
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "jti": uuid.uuid4().hex,
    }
    return _encode(payload)


# ---------------------------------------------------------------------------
# Decoder
# ---------------------------------------------------------------------------


def decode_token(token: str, *, expected_type: TokenType) -> TokenPayload:
    """Decode + validate ``token``. Raises :class:`InvalidTokenError`."""

    try:
        raw = pyjwt.decode(
            token,
            _resolve_secret(),
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp", "iat", "sub", "type", "jti"]},
        )
    except pyjwt.ExpiredSignatureError as exc:
        raise InvalidTokenError("token expired") from exc
    except pyjwt.InvalidTokenError as exc:
        raise InvalidTokenError("invalid token") from exc

    if raw.get("type") != expected_type:
        raise InvalidTokenError(
            f"wrong token type: expected {expected_type}, got {raw.get('type')!r}"
        )

    try:
        return TokenPayload.model_validate(raw)
    except Exception as exc:  # noqa: BLE001 — narrow to validation
        raise InvalidTokenError(f"payload validation failed: {exc}") from exc


def access_expiry_for_subject(token: str, user_id: uuid.UUID) -> int:
    """Return the signed session deadline only for this authenticated reader."""
    claims = decode_token(token, expected_type="access")
    if claims.sub != str(user_id):
        raise InvalidTokenError("access token subject mismatch")
    return claims.exp


def hash_refresh_token(token: str) -> str:
    """Return the SHA-256 hex digest used as the DB whitelist key."""

    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# H-08 SSO: short-lived signed browser transactions and third-party ID tokens.
# Kept here so ``jwt`` stays imported by this module only.
# ---------------------------------------------------------------------------


class ExternalTokenError(ValueError):
    """A third-party (IdP) JWT failed verification."""


class ExternalIssuerError(ExternalTokenError):
    """A third-party JWT has another ``iss`` than expected."""


def encode_transaction(claims: dict[str, object], *, audience: str, ttl: timedelta) -> str:
    """HS256 with the session secret, audience-bound and expiring (never a session token)."""
    return pyjwt.encode(
        {**claims, "aud": audience, "exp": _now() + ttl}, _resolve_secret(), algorithm="HS256"
    )


def decode_transaction(token: str, *, audience: str) -> dict[str, object] | None:
    try:
        return pyjwt.decode(token, _resolve_secret(), algorithms=["HS256"], audience=audience)
    except pyjwt.PyJWTError:
        return None


def unverified_jwt_header(token: str) -> dict[str, object]:
    try:
        return dict(pyjwt.get_unverified_header(token))
    except pyjwt.PyJWTError as exc:
        raise ExternalTokenError("malformed token header") from exc


def jwks_keys(document: dict[str, object]) -> list[tuple[str | None, object]]:
    """``(kid, verification key)`` for every usable key of a JWKS document."""
    try:
        return [(key.key_id, key.key) for key in pyjwt.PyJWKSet.from_dict(document).keys]
    except pyjwt.PyJWTError as exc:
        raise ExternalTokenError("unusable JWKS") from exc


def verify_external_jwt(
    token: str,
    key: object,
    *,
    algorithm: str,
    audience: str,
    issuer: str,
    leeway: int,
) -> dict[str, object]:
    """Signature, ``iss``, ``aud``, ``exp`` and required claims of an IdP ID token."""
    try:
        return pyjwt.decode(
            token,
            key,  # type: ignore[arg-type]
            algorithms=[algorithm],
            audience=audience,
            issuer=issuer,
            leeway=leeway,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except pyjwt.InvalidIssuerError as exc:
        raise ExternalIssuerError("issuer mismatch") from exc
    except pyjwt.PyJWTError as exc:
        raise ExternalTokenError("token rejected") from exc
