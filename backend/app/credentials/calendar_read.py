from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.credentials.definitions.google_workspace_oauth2 import (
    CALENDAR_READ_KEY,
    CALENDAR_READ_SCOPES,
)
from app.credentials.oauth_refresh import resolve_oauth_credential
from app.credentials.service import get_for_user
from app.error_codes import credential_not_found
from app.exceptions import ConflictError
from app.outbound.client import outbound_http_client
from app.services.ag_ui_request_digest import ag_ui_request_digest


def reconnect() -> ConflictError:
    return ConflictError("CALENDAR_RECONNECT", "개인 캘린더 읽기 권한을 다시 연결해 주세요.")


async def account(db: AsyncSession, ctx: OrgContext, cid: UUID):
    cred = await get_for_user(db, cid, ctx, fresh=True)
    if (
        cred is None
        or cred.definition_key != CALENDAR_READ_KEY
        or cred.is_shared
        or cred.scope != "personal"
    ):
        raise credential_not_found()
    if cred.status != "active" or "www.googleapis.com" not in (cred.allowed_hosts or []):
        raise reconnect()
    return cred


@asynccontextmanager
async def calendar_reader(
    db: AsyncSession, ctx: OrgContext, cid: UUID, *, expected_revision: str | None = None
) -> AsyncIterator[httpx.AsyncClient]:
    cred = await account(db, ctx, cid)
    if expected_revision is not None and cred.connection_revision != expected_revision:
        raise reconnect()
    resolved = await resolve_oauth_credential(db, cred)
    values = resolved.values
    if (
        not values
        or not values.get("access_token")
        or not values.get("oauth_connected_at")
        or values.get("scope") != CALENDAR_READ_SCOPES
        or cred.status != "active"
    ):
        raise reconnect()
    async with outbound_http_client(
        https_only=True,
        timeout=10,
        follow_redirects=False,
        headers={"Authorization": f"Bearer {values['access_token']}"},
    ) as client:
        yield client


async def calendars(client: httpx.AsyncClient) -> dict[str, tuple[str, str]]:
    params = {
        "minAccessRole": "reader",
        "fields": "nextPageToken,items(id,summary,accessRole,deleted)",
        "maxResults": "250",
    }
    seen = set()
    result = {}
    for _ in range(100):
        try:
            response = await client.get(
                "https://www.googleapis.com/calendar/v3/users/me/calendarList",
                params=params,
                follow_redirects=False,
            )
            if response.status_code in {401, 403}:
                raise reconnect()
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                break
            for row in data["items"]:
                if (
                    not isinstance(row, dict)
                    or row.get("deleted")
                    or row.get("accessRole") not in {"owner", "reader", "writer"}
                ):
                    continue
                key = row.get("id")
                name = row.get("summary")
                if isinstance(key, str) and key and isinstance(name, str) and name:
                    result[ag_ui_request_digest(["calendar", key])] = (key, name[:160])
            token = data.get("nextPageToken")
            if token is None:
                return result
            if not isinstance(token, str) or not token or token in seen:
                break
            seen.add(token)
            params["pageToken"] = token
        except (httpx.HTTPError, ValueError):
            break
    raise ConflictError("CALENDAR_LIST_FAILED", "캘린더 목록을 확인하지 못했어요.")
