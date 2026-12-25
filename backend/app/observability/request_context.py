"""Attach request metadata without reading ahead of a streaming response."""

import logging
from uuid import UUID, uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.security.conversation_access_log import private_log_route
from app.security.protected_responses import response_cache_headers

logger = logging.getLogger(__name__)


def _route_template(scope: Scope) -> str:
    return getattr(scope.get("route"), "path", "")


def logged_request_id(scope: Scope) -> str:
    """The request number to log; on private routes a caller may not put its own text there."""
    request_id = scope.get("state", {}).get("request_id", "-")
    if private_log_route(_route_template(scope)):
        try:
            return str(UUID(request_id))
        except ValueError:
            return "-"
    return request_id


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = Headers(scope=scope).get("x-request-id") or str(uuid4())
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Request-Id"] = request_id
                headers.update(response_cache_headers(scope))
                if message["status"] >= 500:
                    logger.warning(
                        "Request %s answered %d on %s %s",
                        logged_request_id(scope),
                        message["status"],
                        scope["method"],
                        _route_template(scope) or "an unknown route",
                    )
            await send(message)

        await self.app(scope, receive, send_with_headers)
