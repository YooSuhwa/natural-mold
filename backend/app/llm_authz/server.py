"""The HTTP side: agentgateway asks here once per send, and nobody else may.

Neither the token nor the key is ever written to a log, an error or a trace.
"""

from __future__ import annotations

import hmac
import logging
from collections.abc import Callable
from urllib.parse import unquote

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from app.config import settings
from app.database import platform_session

from .contract import (
    GATEWAY,
    KEY,
    MODEL,
    PATH,
    PATHS,
    REASON,
    TOKEN_HEADERS,
    UNAVAILABLE,
    VERDICT,
    Refusal,
    Refused,
)
from .decision import open_key
from .tokens import MIN_SECRET_BYTES, Grant, TokenUnavailable, secret, verify

logger = logging.getLogger(__name__)
NO_STORE = {"cache-control": "no-store"}


def gateway_secret() -> str:
    value = settings.llm_authz_gateway_secret
    if len(value.encode()) < MIN_SECRET_BYTES:
        raise TokenUnavailable("LLM_AUTHZ_GATEWAY_SECRET is not set (32 bytes or more)")
    return value


def read_grant(request: Request) -> Grant:
    given = request.headers.get(GATEWAY, "").encode()
    if not hmac.compare_digest(given, gateway_secret().encode()):
        raise Refused(Refusal.GATEWAY)
    provider = request.path_params["provider"]
    pattern = PATHS.get(provider)
    if pattern is None:
        raise Refused(Refusal.ROUTE)
    name, prefix = TOKEN_HEADERS[provider]
    value = request.headers.get(name, "")
    if not value.startswith(prefix):
        raise Refused(Refusal.TOKEN_INVALID)
    grant = verify(value.removeprefix(prefix))
    path = pattern.fullmatch(request.headers.get(PATH, ""))
    if request.method != "POST" or path is None or grant.provider != provider:
        raise Refused(Refusal.ROUTE)
    named = unquote(path["model"]) if "model" in pattern.groupindex else request.headers.get(MODEL)
    if named != grant.model_name.removeprefix("models/"):
        raise Refused(Refusal.ROUTE)
    return grant


def _refuse(status: int, verdict: str, reason: str) -> Response:
    return JSONResponse(
        {"error": {"type": "moldy_gateway", "code": reason, "message": "The send was refused."}},
        status_code=status,
        headers={VERDICT: verdict, REASON: reason, **NO_STORE},
    )


def create_app(maker: Callable[[], AsyncSession] | None = None) -> Starlette:
    secret()
    gateway_secret()

    async def authorize(request: Request) -> Response:
        grant: Grant | None = None
        try:
            grant = read_grant(request)
            key = await open_key(grant, maker=maker)
        except Refused as refused:
            logger.warning(
                "llm send refused: %s attempt=%s provider=%s",
                refused.reason.value,
                grant.attempt_id if grant else "-",
                request.path_params["provider"],
            )
            return _refuse(403, "denied", refused.reason.value)
        except Exception as error:
            logger.error(
                "llm authorization failed: %s attempt=%s",
                type(error).__name__,
                grant.attempt_id if grant else "-",
            )
            return _refuse(503, "unavailable", UNAVAILABLE)
        return Response(headers={VERDICT: "allowed", KEY: key, **NO_STORE})

    async def live(_: Request) -> Response:
        return JSONResponse({"status": "ok"})

    async def ready(_: Request) -> Response:
        try:
            async with platform_session("llm_authz.readiness") as db:
                await db.execute(text("SELECT 1"))
        except Exception:
            return JSONResponse({"status": "database unavailable"}, status_code=503)
        return JSONResponse({"status": "ok"})

    return Starlette(
        routes=[
            Route("/healthz", live),
            Route("/readyz", ready),
            Route("/authorize/{provider}", authorize, methods=["GET", "POST"]),
        ]
    )
