from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.policies import PUBLIC, SELF, authz_policy
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.connections import authorization, callbacks, profiles, service
from app.connections.versioning import IfMatch, etag
from app.credentials.oauth_browser import forget_browser, started_here
from app.dependencies import get_db, get_org_context, verify_csrf
from app.routers.credential_oauth import _oauth_callback_html, other_browser_page
from app.schemas.connection import (
    BeginConnection,
    ConnectionActive,
    ConnectionCatalog,
    ConnectionData,
    ConnectionForm,
    ConnectionRedirect,
    ConnectionRemoved,
    ConnectionView,
    EditConnection,
    Reconnect,
)

router = APIRouter(prefix="/api/connections", tags=["connections"])


def _mutation(
    request: Request,
    response: Response,
    if_match: str | None = Header(None, alias="If-Match"),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
    _csrf: None = Depends(verify_csrf),
) -> authorization.Flow:
    return authorization.Flow(db, context, authz, request, response, IfMatch(if_match))


@router.get("")
@authz_policy(SELF)
async def my_connections(
    response: Response,
    definition_key: str | None = Query(default=None, min_length=1, max_length=80),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> list[ConnectionView]:
    response.headers["ETag"] = await etag(db, context)
    return await profiles.list_profiles(db, context, authz, definition_key)


@router.get("/catalog")
@authz_policy(SELF)
async def connection_catalog(
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> ConnectionCatalog:
    response.headers["ETag"] = await etag(db, context)
    return await profiles.catalog(db, context)


@router.post("/start")
@authz_policy(SELF)
async def start_connection(
    response: Response,
    payload: BeginConnection,
    flow: Annotated[authorization.Flow, Depends(_mutation)],
) -> ConnectionForm | ConnectionRedirect:
    result = await authorization.begin(flow, payload)
    await flow.db.flush()
    response.headers["ETag"] = await etag(flow.db, flow.ctx)
    await flow.db.commit()
    return result


@router.get("/oauth/callback", name="connection_oauth_callback")
@authz_policy(PUBLIC)
async def connection_oauth_callback(
    request: Request,
    db: AsyncSession = Depends(get_db),
    state: str = Query(min_length=1, max_length=256),
    code: str | None = Query(default=None, max_length=8192),
    iss: str | None = Query(default=None, max_length=2048),
    error: str | None = Query(default=None),
) -> HTMLResponse:
    if not started_here(request, state):
        return await other_browser_page(db, state, "connection")
    result = await callbacks.external_callback(db, state, code if error is None else None, iss)
    await db.commit()
    return _oauth_callback_html(
        {
            "type": "moldy.oauth.completed" if result.success else "moldy.oauth.failed",
            "connectionId": str(result.connection_id),
        },
        result.origin,
        title="Moldy",
        text="계정을 연결했습니다. 이 창을 닫아 주세요."
        if result.success
        else "연결하지 못했습니다. 이 창을 닫고 다시 시도해 주세요.",
        headers=forget_browser(str(request.url_for("connection_oauth_callback")), state),
    )


@router.get("/{connection_id}")
@authz_policy(SELF)
async def my_connection(
    response: Response,
    connection_id: UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> ConnectionView:
    response.headers["ETag"] = await etag(db, context)
    row = await service.owned_profile(db, context, connection_id)
    return await profiles.view(db, context, authz, row)


@router.post("/{connection_id}/complete")
@authz_policy(SELF)
async def complete_connection(
    response: Response,
    connection_id: UUID,
    payload: ConnectionData,
    flow: Annotated[authorization.Flow, Depends(_mutation)],
) -> ConnectionActive | ConnectionRedirect:
    result = await authorization.complete_form(flow, connection_id, payload)
    response.headers["ETag"] = await etag(flow.db, flow.ctx)
    return result


@router.post("/{connection_id}/reconnect")
@authz_policy(SELF)
async def reconnect(
    response: Response,
    connection_id: UUID,
    flow: Annotated[authorization.Flow, Depends(_mutation)],
    payload: Reconnect | None = None,
) -> ConnectionForm | ConnectionRedirect:
    result = await authorization.reconnect(flow, connection_id, payload or Reconnect())
    await flow.db.flush()
    response.headers["ETag"] = await etag(flow.db, flow.ctx)
    await flow.db.commit()
    return result


@router.patch("/{connection_id}")
@authz_policy(SELF)
async def edit_connection(
    response: Response,
    connection_id: UUID,
    payload: EditConnection,
    flow: Annotated[authorization.Flow, Depends(_mutation)],
) -> ConnectionView:
    updated = await profiles.edit_profile(
        flow.db, flow.ctx, flow.authz, connection_id, payload, match=flow.match
    )
    await flow.db.flush()
    response.headers["ETag"] = await etag(flow.db, flow.ctx)
    await flow.db.commit()
    return updated


@router.delete("/{connection_id}")
@authz_policy(SELF)
async def remove_connection(
    response: Response, connection_id: UUID, flow: Annotated[authorization.Flow, Depends(_mutation)]
) -> ConnectionRemoved:
    result = await profiles.disconnect(
        flow.db, flow.ctx, flow.authz, connection_id, match=flow.match
    )
    await flow.db.flush()
    response.headers["ETag"] = await etag(flow.db, flow.ctx)
    await flow.db.commit()
    return result
