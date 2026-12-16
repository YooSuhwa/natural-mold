"""Authenticated, run-scoped MCP Apps RemoteHost command endpoint."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.credentials import connection_requirements as requirements
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context, verify_csrf
from app.schemas.mcp_apps import (
    McpAppsCallToolCommand,
    McpAppsCommand,
    McpAppsListResourcesCommand,
    McpAppsReadResourceCommand,
    McpAppWidgetResult,
)
from app.services import mcp_apps_service
from app.services.audit_service import record_self_event

router = APIRouter(tags=["mcp-apps"])


@router.get(
    "/api/conversations/{conversation_id}/runs/{run_id}/mcp-apps/{tool_call_id:path}",
    response_model_exclude_none=True,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def read_mcp_app_widget_result(
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    tool_call_id: Annotated[str, Path(min_length=1, max_length=255)],
    binding_id: uuid.UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    _user: CurrentUser = Depends(get_current_user),
    org_context: OrgContext = Depends(get_org_context),
) -> McpAppWidgetResult:
    headers = {"Cache-Control": "private, no-store"}
    response.headers.update(headers)
    try:
        context = await mcp_apps_service.authorize_binding(
            db,
            conversation_id=conversation_id,
            run_id=run_id,
            tool_call_id=tool_call_id,
            binding_id=binding_id,
            context=org_context,
        )
        return await mcp_apps_service.read_widget_result(db, context)
    except mcp_apps_service.McpAppsError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=_error_detail(exc, org_context),
            headers=headers,
        ) from exc


@router.post(
    "/api/conversations/{conversation_id}/runs/{run_id}/mcp-apps/{tool_call_id:path}",
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def execute_mcp_apps_command(
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    tool_call_id: Annotated[str, Path(min_length=1, max_length=255)],
    command: McpAppsCommand,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    org_context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> dict[str, Any]:
    try:
        context = await mcp_apps_service.authorize_binding(
            db,
            conversation_id=conversation_id,
            run_id=run_id,
            tool_call_id=tool_call_id,
            context=org_context,
        )
        match command:
            case McpAppsReadResourceCommand():
                _verify_params_context(
                    context.binding.mcp_server_id,
                    context.binding.resource_uri,
                    server_id=command.params.server_id,
                    resource_uri=command.params.uri,
                )
                result = await mcp_apps_service.read_bound_resource(db, context)
                if command.method == "resources/read":
                    result = {
                        "contents": [
                            {
                                "uri": result["uri"],
                                "mimeType": result["mimeType"],
                                "text": result["html"],
                                "_meta": {"ui": result["meta"]},
                            }
                        ]
                    }
            case McpAppsListResourcesCommand():
                _verify_params_context(
                    context.binding.mcp_server_id,
                    context.binding.resource_uri,
                    server_id=command.params.server_id,
                )
                result = await mcp_apps_service.list_bound_resources(context)
            case McpAppsCallToolCommand():
                _verify_params_context(
                    context.binding.mcp_server_id,
                    context.binding.resource_uri,
                    server_id=command.params.server_id,
                )
                result = await mcp_apps_service.call_bound_tool(
                    db,
                    context,
                    tool_name=command.params.name,
                    arguments=command.params.arguments,
                )
        await record_self_event(
            db,
            user,
            action=f"mcp_app.{command.method.replace('/', '.')}",
            target_type="mcp_app_invocation_binding",
            target_id=context.binding.id,
            request=request,
            run_id=run_id,
            metadata={
                "method": command.method,
                "mcp_server_id": str(context.binding.mcp_server_id),
                "mcp_tool_id": str(context.binding.mcp_tool_id),
            },
        )
        await db.commit()
        return result
    except mcp_apps_service.McpAppsError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=_error_detail(exc, org_context),
        ) from exc


def _error_detail(exc: mcp_apps_service.McpAppsError, viewer: OrgContext) -> dict[str, Any]:
    """The error, plus the viewer's public connection requirements for the host's card;
    the widget itself only ever receives the message."""
    detail: dict[str, Any] = {"code": exc.code, "message": exc.message}
    if exc.connection:
        detail["connection"] = requirements.details_of(
            [
                requirements.to_public(req, viewer_user_id=viewer.user_id, can_view_config=False)
                for req in exc.connection
            ]
        )
    return detail


def _verify_params_context(
    bound_server_id: uuid.UUID,
    bound_resource_uri: str,
    *,
    server_id: str | None,
    resource_uri: str | None = None,
) -> None:
    if server_id is not None and server_id != str(bound_server_id):
        raise mcp_apps_service.McpAppsError(
            "mcp_app_server_mismatch", "server does not match the bound context", 403
        )
    if resource_uri is not None and resource_uri != bound_resource_uri:
        raise mcp_apps_service.McpAppsError(
            "mcp_app_resource_mismatch", "resource does not match the bound context", 403
        )


__all__ = ["router"]
