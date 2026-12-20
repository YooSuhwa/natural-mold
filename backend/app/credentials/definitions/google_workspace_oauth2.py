"""Google Workspace OAuth2 (Gmail, Calendar, Drive — shared client)."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any

from app.credentials.authenticate import GenericAuth
from app.credentials.domain import CredentialDefinition
from app.credentials.field import FieldDef, FieldKind
from app.outbound.client import outbound_http_client

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 — OAuth endpoint URL, not a secret


GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOOL_SCOPES = (
    "https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/calendar.events"
)


CALENDAR_READ_KEY = "google_calendar_read_oauth2"
CALENDAR_READ_SCOPES = "https://www.googleapis.com/auth/calendar.calendarlist.readonly https://www.googleapis.com/auth/calendar.events.readonly"


class InvalidGoogleGrant(ValueError):
    """The popup did not provide a usable offline grant."""


async def _refresh(credentials: dict[str, Any], *, calendar_read: bool = False) -> dict[str, Any]:
    """Exchange the popup code, or refresh an existing grant outside the popup."""

    refresh_token = credentials.get("refresh_token")
    client_id = credentials.get("client_id")
    client_secret = credentials.get("client_secret")
    code = credentials.get("authorization_code")
    if not client_id or not client_secret or not (code or refresh_token):
        raise RuntimeError(
            "google_workspace_oauth2: client_id, client_secret and refresh_token "
            "are all required for refresh"
        )
    form = {"client_id": client_id, "client_secret": client_secret}
    if code:
        form.update(
            grant_type="authorization_code",
            code=code,
            redirect_uri=credentials["redirect_uri"],
            code_verifier=credentials["code_verifier"],
        )
    else:
        form.update(grant_type="refresh_token", refresh_token=refresh_token)
    async with outbound_http_client(timeout=15.0, https_only=True) as client:
        response = await client.post(GOOGLE_TOKEN_URL, data=form)
        if code and response.status_code in (400, 401):
            raise InvalidGoogleGrant
        response.raise_for_status()
        body = response.json()
    if code and not all(
        isinstance(body.get(k), str) and body[k].strip() for k in ("access_token", "refresh_token")
    ):
        raise InvalidGoogleGrant
    if calendar_read:
        if not isinstance(body.get("access_token"), str) or not body["access_token"].strip():
            raise InvalidGoogleGrant
        if (code or "scope" in body) and set(str(body.get("scope", "")).split()) != set(
            CALENDAR_READ_SCOPES.split()
        ):
            raise InvalidGoogleGrant
    elif (
        code
        and "scope" in body
        and not set(GOOGLE_TOOL_SCOPES.split()).issubset(str(body["scope"]).split())
    ):
        raise InvalidGoogleGrant
    expires_in = int(body.get("expires_in") or 3600)
    return {
        **({"refresh_token": body["refresh_token"]} if code else {}),
        "access_token": body.get("access_token", ""),
        "expires_at": time.time() + expires_in,
        **({"scope": CALENDAR_READ_SCOPES} if calendar_read else {}),
    }


definition = CredentialDefinition(
    key="google_workspace_oauth2",
    personal=True,
    display_name="Google Workspace OAuth2",
    icon_id="google",
    documentation_url="https://developers.google.com/identity/protocols/oauth2",
    category="oauth",
    hosts=("oauth2.googleapis.com", "gmail.googleapis.com", "www.googleapis.com"),
    properties=[
        FieldDef(
            name="client_id",
            display_name="Client ID",
            kind=FieldKind.STRING,
            required=True,
        ),
        FieldDef(
            name="client_secret",
            display_name="Client Secret",
            kind=FieldKind.PASSWORD,
            required=True,
            type_options={"password": True},
        ),
        FieldDef(
            name="refresh_token",
            display_name="Refresh Token",
            kind=FieldKind.PASSWORD,
            required=True,
            type_options={"password": True, "expirable": False},
            description=("Long-lived refresh token issued via the OAuth2 consent flow."),
        ),
        FieldDef(
            name="access_token",
            display_name="Access Token",
            kind=FieldKind.PASSWORD,
            required=False,
            type_options={"password": True, "expirable": True},
        ),
        FieldDef(
            name="expires_at",
            display_name="Expires At",
            kind=FieldKind.NUMBER,
            required=False,
            description="Unix epoch seconds for the current access_token expiry.",
        ),
    ],
    authenticate=GenericAuth(
        properties={
            "headers": {
                "Authorization": "=Bearer {{ $credentials.access_token }}",
            }
        }
    ),
    pre_authentication=_refresh,
)


async def _refresh_calendar(credentials: dict[str, Any]) -> dict[str, Any]:
    return await _refresh(credentials, calendar_read=True)


calendar_read = replace(
    definition,
    key=CALENDAR_READ_KEY,
    display_name="Google Calendar (read only)",
    scopes=("personal",),
    hosts=("oauth2.googleapis.com", "www.googleapis.com"),
    properties=[
        field for field in definition.properties if field.name in ("client_id", "client_secret")
    ],
    pre_authentication=_refresh_calendar,
)
