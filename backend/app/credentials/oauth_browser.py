"""Only the browser that started an OAuth sign-in can finish it: one signed cookie per sign-in."""

from __future__ import annotations

from datetime import timedelta
from typing import Final
from urllib.parse import urlsplit

from fastapi import Request, Response

from app.auth.jwt import decode_transaction, encode_transaction
from app.config import settings
from app.credentials.oauth_service import OAUTH_STATE_TTL_SECONDS, hash_oauth_state

_AUDIENCE: Final = "moldy-oauth-browser"


def _cookie(state: str) -> str:
    return "moldy_oauth_" + hash_oauth_state(state)[:16]


def remember_browser(response: Response, callback: str, state: str) -> None:
    """A fetch starts the sign-in, so a cross-site frontend needs ``SameSite=None`` here too."""
    ttl = timedelta(seconds=OAUTH_STATE_TTL_SECONDS)
    response.set_cookie(
        _cookie(state),
        encode_transaction({"st": hash_oauth_state(state)}, audience=_AUDIENCE, ttl=ttl),
        max_age=OAUTH_STATE_TTL_SECONDS,
        path=urlsplit(callback).path,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="none" if settings.cookie_samesite == "none" else "lax",
    )


def started_here(request: Request, state: str) -> bool:
    claims = decode_transaction(request.cookies.get(_cookie(state), ""), audience=_AUDIENCE)
    return claims is not None and claims.get("st") == hash_oauth_state(state)


def forget_browser(callback: str, state: str) -> dict[str, str]:
    """Headers for the response that ends the sign-in."""
    response = Response()
    response.delete_cookie(_cookie(state), path=urlsplit(callback).path)
    return {"Set-Cookie": response.headers["set-cookie"]}
