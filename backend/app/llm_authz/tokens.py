"""The token of one send. It names the attempt and opens nothing without its database row."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import jwt

from app.config import settings
from app.llm_gateway.contracts import RouteCall, Ticket

from .contract import Refusal, Refused, official

ISSUER: Final = "moldy-worker"
AUDIENCE: Final = "moldy-llm-authz"
ALGORITHM: Final = "HS256"
LIFETIME_SECONDS: Final = 60
MIN_SECRET_BYTES: Final = 32
PLATFORM: Final = "platform"
_REQUIRED: Final = ("iss", "aud", "iat", "exp", "jti", "tid", "prv", "mdl", "cid")


class TokenUnavailable(RuntimeError):
    code = "llm_attempt_token_unavailable"


@dataclass(frozen=True, slots=True)
class Grant:
    attempt_id: UUID
    tenant_id: UUID
    org_id: UUID | None
    provider: str
    model_name: str
    credential_id: UUID | None


def secret() -> str:
    value = settings.llm_authz_token_secret
    if len(value.encode()) < MIN_SECRET_BYTES:
        raise TokenUnavailable("LLM_AUTHZ_TOKEN_SECRET is not set (32 bytes or more)")
    return value


async def issue_token(call: RouteCall, ticket: Ticket) -> str:
    """Sign the token of ``ticket``. The ledger must have recorded the attempt before this."""
    route, spec = call.route, call.spec
    if call.effect_id is None or not official(route.provider, route.base_url):
        raise TokenUnavailable("only a recorded send to a provider's own address gets a token")
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": now,
        "exp": now + LIFETIME_SECONDS,
        "jti": str(ticket.attempt_id),
        "tid": str(spec.tenant_id),
        "prv": route.provider,
        "mdl": route.model_name,
        "cid": str(route.credential_id) if route.credential_id else PLATFORM,
    }
    if spec.user_id is not None and spec.org_id is not None:
        claims["oid"] = str(spec.org_id)
    return jwt.encode(claims, secret(), algorithm=ALGORITHM)


def verify(token: str) -> Grant:
    try:
        claims = jwt.decode(
            token,
            secret(),
            algorithms=[ALGORITHM],
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": list(_REQUIRED)},
        )
        if int(claims["exp"]) - int(claims["iat"]) > LIFETIME_SECONDS:
            raise ValueError("lifetime")
        credential = str(claims["cid"])
        return Grant(
            UUID(str(claims["jti"])),
            UUID(str(claims["tid"])),
            UUID(str(claims["oid"])) if "oid" in claims else None,
            str(claims["prv"]),
            str(claims["mdl"]),
            None if credential == PLATFORM else UUID(credential),
        )
    except (jwt.PyJWTError, ValueError) as error:
        raise Refused(Refusal.TOKEN_INVALID) from error
