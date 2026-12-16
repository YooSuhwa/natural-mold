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
    sid: uuid.UUID | None = None
    session_version: int = Field(default=0, ge=0, strict=True)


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


def session_cutover() -> int | None:
    if settings.auth_sid_cutover_at is None and settings.app_env == "dev":
        return 0
    return settings.auth_sid_cutover_at


def issue_session_ids() -> bool:
    cutover = session_cutover()
    # Unscheduled upgrades issue SIDs immediately but keep accepting signed legacy
    # tokens until expiry. Only an explicit cutover changes their acceptance window.
    return cutover is None or int(_now().timestamp()) >= cutover


def _session_token(payload: dict[str, object], sid: uuid.UUID | None) -> str:
    if sid is not None:
        payload["sid"] = str(sid)
    elif issue_session_ids():
        raise ValueError("session id required after cutover")
    return _encode(payload)


def _check_session_claim(raw: dict, kind: TokenType) -> None:
    if "sid" in raw:
        if not isinstance(raw["sid"], str):
            raise InvalidTokenError("invalid session id")
        return
    cutover = session_cutover()
    if cutover is None:
        return
    lifetime = (
        settings.refresh_token_expire_days * 86400
        if kind == "refresh"
        else settings.access_token_expire_minutes * 60
    )
    if (
        type(raw["iat"]) is not int
        or raw["iat"] >= cutover
        or int(_now().timestamp()) >= cutover + lifetime
    ):
        raise InvalidTokenError("legacy token expired")


def create_access_token(
    user_id: uuid.UUID,
    *,
    is_super_user: bool = False,
    session_version: int = 0,
    sid: uuid.UUID | None,
) -> str:
    now = _now()
    exp = now + timedelta(minutes=settings.access_token_expire_minutes)
    payload: dict[str, object] = {
        "sub": str(user_id),
        "type": "access",
        "session_version": session_version,
        "is_super_user": is_super_user,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "jti": uuid.uuid4().hex,
    }
    return _session_token(payload, sid)


def create_refresh_token(
    user_id: uuid.UUID, *, session_version: int = 0, sid: uuid.UUID | None
) -> tuple[str, str, str]:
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
        "session_version": session_version,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "jti": jti,
    }
    token = _session_token(payload, sid)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return token, jti, digest


def create_csrf_token(
    user_id: uuid.UUID, *, session_version: int = 0, sid: uuid.UUID | None
) -> str:
    now = _now()
    exp = now + timedelta(minutes=settings.csrf_token_expire_minutes)
    payload: dict[str, object] = {
        "sub": str(user_id),
        "type": "csrf",
        "session_version": session_version,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "jti": uuid.uuid4().hex,
    }
    return _session_token(payload, sid)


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

    _check_session_claim(raw, expected_type)
    try:
        return TokenPayload.model_validate(raw)
    except Exception as exc:
        raise InvalidTokenError("payload validation failed") from exc


def access_expiry_for_subject(token: str, user_id: uuid.UUID) -> int:
    """Return the signed session deadline only for this authenticated reader."""
    claims = decode_token(token, expected_type="access")
    if claims.sub != str(user_id):
        raise InvalidTokenError("access token subject mismatch")
    return claims.exp


def hash_refresh_token(token: str) -> str:
    """Return the SHA-256 hex digest used as the DB whitelist key."""

    return hashlib.sha256(token.encode("utf-8")).hexdigest()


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
