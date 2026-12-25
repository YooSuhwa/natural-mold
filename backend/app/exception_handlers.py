from __future__ import annotations

import logging
import uuid
from collections.abc import Collection, Mapping

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.authz.execution_lock_cursor import ExecutionProofError
from app.credentials import connection_requirements as requirements
from app.exceptions import AppError
from app.observability.request_context import logged_request_id
from app.routers.conversation_gate_http import AG_UI_SUBMIT
from app.security.conversation_access_log import (
    COMPANY_POLICY,
    COMPANY_PREVIEW,
    private_log_route,
    room_log_route,
)
from app.security.protected_responses import response_cache_headers

logger = logging.getLogger(__name__)


_AG_UI_INPUT_FIELDS = frozenset(
    {
        "threadId",
        "runId",
        "protocolVersion",
        "parentRunId",
        "state",
        "messages",
        "tools",
        "context",
        "forwardedProps",
        "resume",
    }
)


def _safe_validation_details(
    exc: RequestValidationError, declared: Mapping[str, Collection[str]]
) -> list[dict[str, object]]:
    fields: dict[tuple[str, ...], str] = {}
    for error in exc.errors():
        location = tuple(error.get("loc", ()))
        source = location[0] if location and location[0] in declared else "body"
        field = (source,)
        if len(location) >= 2 and location[1] in declared[source]:
            field = (source, location[1])
        fields[field] = (
            "missing" if field == location and error.get("type") == "missing" else "invalid"
        )
    return [{"loc": list(field), "type": category} for field, category in fields.items()]


def _room_validation_fields(route: APIRoute) -> dict[str, Collection[str]]:
    def model_fields(annotation: object) -> Collection[str]:
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            return annotation.model_fields.keys()
        return ()

    body = route.body_field
    query: set[str] = set()
    for field in route.dependant.query_params:
        query.update(model_fields(field.field_info.annotation) or (field.alias,))
    return {
        "body": model_fields(body.field_info.annotation) if body else (),
        "path": route.param_convertors.keys(),
        "query": query,
    }


def _internal_error_response(request: Request) -> JSONResponse:
    headers = dict(response_cache_headers(request.scope))
    if request_id := getattr(request.state, "request_id", None):
        headers["X-Request-Id"] = request_id
    return JSONResponse(
        status_code=500,
        content={"error": {"code": "INTERNAL_ERROR", "message": "서버 오류가 발생했습니다"}},
        headers=headers,
    )


class UnhandledErrorResponse:
    """Answer an unhandled error inside the CORS headers; the generic handler still logs it."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        started = False

        async def watched_send(message: Message) -> None:
            nonlocal started
            started = True
            await send(message)

        try:
            await self.app(scope, receive, watched_send)
        except Exception:
            if scope["type"] == "http" and not started:
                await _internal_error_response(Request(scope))(scope, receive, send)
            raise


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        if exc.code in {
            "forbidden",
            "csrf_mismatch",
            "not_authenticated",
            "tenant_suspended",
            "tenant_unavailable",
            "permission_required",
            "capability_required",
        }:
            from app.services import audit_service

            template = getattr(request.scope.get("route"), "path", "")
            protected = private_log_route(template)
            path = template if protected else request.url.path
            current_user = getattr(request.state, "current_user", None)
            org_context = getattr(request.state, "org_context", None)
            event = {
                "actor_type": "user" if current_user else "public",
                "actor_user_id": getattr(current_user, "id", None),
                "actor_email_snapshot": None if protected else getattr(current_user, "email", None),
                "owner_user_id": getattr(current_user, "id", None),
                "owner_email_snapshot": None if protected else getattr(current_user, "email", None),
                "action": (
                    "auth.csrf_denied" if exc.code == "csrf_mismatch" else "auth.access_denied"
                ),
                "target_type": "http_request",
                "target_id": path,
                "outcome": "denied",
                "reason_code": exc.code,
                "reason_message": None if protected else exc.message,
                "request": None if protected else request,
                "metadata": {"method": request.method, "path": path},
            }
            if protected:
                event["request_id_override"] = str(uuid.uuid4())
            if org_context is None:
                await audit_service.record_platform_event_best_effort(**event)
            else:
                await audit_service.record_event_best_effort(tenant=org_context, **event)
        if requirements.requirements_of(exc):
            current_user = getattr(request.state, "current_user", None)
            requirements.publish(
                exc, viewer_user_id=getattr(current_user, "id", None), can_view_config=False
            )
        error: dict[str, object] = {"code": exc.code, "message": exc.message}
        if exc.details is not None:
            error["details"] = jsonable_encoder(exc.details)
        return JSONResponse(status_code=exc.status, content={"error": error})

    @app.exception_handler(ExecutionProofError)
    async def execution_proof_error_handler(
        request: Request, exc: ExecutionProofError
    ) -> JSONResponse:
        template = getattr(request.scope.get("route"), "path", "")
        logger.warning(
            "execution proof denied: %s %s",
            exc.code,
            template if private_log_route(template) else request.url.path,
        )
        return JSONResponse(
            status_code=409,
            content={"error": {"code": exc.code, "message": "실행 권한 확인에 실패했습니다"}},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        route = request.scope.get("route")
        path = getattr(route, "path", "")
        if request.method == "POST" and path == AG_UI_SUBMIT:
            details = _safe_validation_details(
                exc, {"body": _AG_UI_INPUT_FIELDS, "path": {"conversation_id"}}
            )
        elif path.startswith("/api/moldy/private/"):
            details = _safe_validation_details(
                exc,
                {
                    "body": {"text", "revision", "request_id", "model_id", "resume"},
                    "path": {"session_id"},
                },
            )
        elif path in (COMPANY_POLICY, COMPANY_PREVIEW):
            from app.schemas.conversation_gate import ConversationGateUpdate

            details = _safe_validation_details(
                exc, {"body": ConversationGateUpdate.model_fields.keys(), "path": {"tenant_id"}}
            )
        elif isinstance(route, APIRoute) and room_log_route(path) is not None:
            details = _safe_validation_details(exc, _room_validation_fields(route))
        else:
            details = exc.errors()
            for error in details:
                error.pop("input", None)
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "입력값 검증에 실패했습니다",
                    "details": jsonable_encoder(details),
                }
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = f"HTTP_{exc.status_code}"
        message = "HTTP 오류가 발생했습니다"
        details = None

        if isinstance(exc.detail, str):
            message = exc.detail
        elif isinstance(exc.detail, dict):
            detail_code = exc.detail.get("code")
            detail_message = exc.detail.get("message") or exc.detail.get("detail")
            if isinstance(detail_code, str):
                code = detail_code
            message = detail_message if isinstance(detail_message, str) else str(exc.detail)
            details = jsonable_encoder(exc.detail)
        elif exc.detail is not None:
            message = str(exc.detail)
            details = jsonable_encoder(exc.detail)

        error: dict[str, object] = {"code": code, "message": message}
        if details is not None:
            error["details"] = details
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": error},
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def generic_error_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception(
            "Unhandled exception in request %s: %s", logged_request_id(request.scope), exc
        )
        return _internal_error_response(request)

    @app.exception_handler(SQLAlchemyError)
    async def database_error_handler(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        template = getattr(request.scope.get("route"), "path", "")
        if room_log_route(template) is None:
            raise exc
        logger.error("Database error on %s (%s)", template, type(exc).__name__)
        return _internal_error_response(request)
