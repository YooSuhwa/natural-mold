"""Credential OAuth2 routes (moved out of ``credentials``; mounted there).

- ``POST /api/oauth2-credential/auth/{id}``     start OAuth2 authorize flow
- ``GET  /api/oauth2-credential/callback``      OAuth2 callback handler (RFC 9207 ``iss``)
- ``GET  /.well-known/oauth-client/{deployment}`` Client ID Metadata Document (F-15)
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.policies import PUBLIC, SELF, authz_policy
from app.config import settings
from app.credentials import oauth_service
from app.credentials.mcp_oauth_spec import client_metadata_document
from app.credentials.oauth_browser import forget_browser, remember_browser, started_here
from app.credentials.oauth_callback_scope import live_callback_state
from app.dependencies import get_db, get_org_context, verify_csrf
from app.schemas.credential import OAuth2AuthStartRequest, OAuth2AuthStartResponse
from app.services.tool_connection_waits import request_checks_after_change

oauth_router = APIRouter(prefix="/api/oauth2-credential", tags=["credentials"])
well_known_router = APIRouter(prefix="/.well-known", tags=["credentials"])
_ERROR_CODE = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def _script_json(value: Any) -> str:
    return json.dumps(value).replace("<", "\\u003c")


def _oauth_callback_html(
    message: dict[str, str],
    target_origin: str | None,
    *,
    title: str,
    text: str,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    """Tell the window that opened this one how the sign-in ended, and close this one."""
    targets = [target_origin] if target_origin else settings.cors_origins_list
    body = f"""<!doctype html>
<html>
  <head><meta charset="utf-8"><title>{title}</title></head>
  <body>
    <p>{text}</p>
    <script>
      if (window.opener) {{
        for (const origin of {_script_json(targets)}) {{
          window.opener.postMessage({_script_json(message)}, origin);
        }}
      }}
      window.close();
    </script>
  </body>
</html>"""
    return HTMLResponse(content=body, status_code=status_code, headers=headers)


async def other_browser_page(
    db: AsyncSession, state: str, origin: Literal["credential", "connection"]
) -> HTMLResponse:
    """Refuse without spending the sign-in, which its own browser can still finish."""
    pending = await live_callback_state(
        db, oauth_service.hash_oauth_state(state), oauth_service.utcnow_naive(), origin=origin
    )
    if pending is None:
        raise HTTPException(status_code=400, detail="invalid or expired state")
    return _oauth_callback_html(
        {
            "type": "moldy.oauth.failed",
            **({"credentialId": str(pending.credential_id)} if pending.credential_id else {}),
            **({"connectionId": str(pending.profile_id)} if pending.profile_id else {}),
            "reason": "other_browser",
        },
        pending.return_to,
        title="Moldy",
        text="연결을 시작한 브라우저인지 확인하지 못해 계정을 연결하지 않았습니다. "
        "이 창을 닫고 처음 시작한 브라우저에서 다시 시도해 주세요.",
        status_code=400,
    )


@oauth_router.post("/auth/{credential_id}", response_model=OAuth2AuthStartResponse)
@authz_policy(SELF)
async def oauth2_auth_start(
    credential_id: uuid.UUID,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    payload: OAuth2AuthStartRequest | None = Body(None),
) -> OAuth2AuthStartResponse:
    """Start the OAuth2 authorize flow (orchestration in ``oauth_service``)."""

    callback = str(request.url_for("oauth2_callback"))
    result = await oauth_service.start_oauth(
        db,
        context=context,
        credential_id=credential_id,
        fallback_redirect_uri=callback,
        return_to=request.headers.get("origin"),
        requested_scope=payload.scope if payload else None,
    )
    await db.commit()
    remember_browser(response, callback, result.state)
    return OAuth2AuthStartResponse(
        authorization_url=result.authorization_url,
        state=result.state,
    )


@oauth_router.get("/callback", name="oauth2_callback")
@authz_policy(PUBLIC)
async def oauth2_callback(
    request: Request,
    code: str | None = Query(None),
    state: str = Query(""),
    iss: str | None = Query(None),
    error: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    """Exchange ``code`` for tokens (orchestration in ``oauth_service``).

    Without a code, for example when the person declined, the pending sign-in ends and the
    opener learns the provider's error code. The provider's description is never passed on.
    """

    if not started_here(request, state):
        return await other_browser_page(db, state, "credential")
    finished = forget_browser(str(request.url_for("oauth2_callback")), state)
    if error is not None or code is None:
        cancelled = await oauth_service.cancel_authorization(db, state=state)
        await db.commit()
        reason = error if error and _ERROR_CODE.fullmatch(error) else "authorization_failed"
        return _oauth_callback_html(
            {
                "type": "moldy.oauth.failed",
                "credentialId": str(cancelled.credential_id),
                **({"connectionId": str(cancelled.profile_id)} if cancelled.profile_id else {}),
                "reason": reason,
            },
            cancelled.return_to,
            title="Moldy",
            text="연결하지 못했습니다. 이 창을 닫고 다시 시도해 주세요.",
            headers=finished,
        )
    try:
        result = await oauth_service.handle_callback(db, code=code, state=state, iss=iss)
    except oauth_service.OAuthResponseRejected as exc:
        await db.commit()
        exc.headers = finished
        raise
    await db.commit()
    await request_checks_after_change(
        db,
        tenant_id=result.tenant_id,
        credential_id=result.credential_id,
        user_id=result.user_id,
        org_id=result.org_id,
    )
    return _oauth_callback_html(
        {
            "type": "moldy.oauth.completed",
            "credentialId": str(result.credential_id),
            **({"connectionId": str(result.profile_id)} if result.profile_id else {}),
        },
        result.return_to,
        title="Moldy OAuth Complete",
        text="OAuth authorization completed. You can close this window.",
        headers=finished,
    )


@well_known_router.get("/oauth-client/{deployment}")
@authz_policy(PUBLIC)
async def oauth_client_metadata_document(deployment: str) -> dict[str, Any]:
    """Moldy's public OAuth Client ID Metadata Document (plan 11.4.1).

    Served only when ``mcp_oauth_client_metadata_base_url`` is configured.
    """

    document = client_metadata_document(deployment)
    if document is None:
        raise HTTPException(status_code=404, detail="Not Found")
    return document
