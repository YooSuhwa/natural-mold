from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import settings


class SkillBodyLimit:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (
            scope["type"] != "http"
            or scope["method"] not in {"POST", "PUT", "PATCH"}
            or not path.startswith(("/api/skills", "/api/skill-intakes", "/api/skill-builder"))
        ):
            await self.app(scope, receive, send)
            return
        multipart = Headers(scope=scope).get("content-type", "").lower().startswith("multipart/")
        mib = 1024**2
        limit = (
            (5 * mib if "/files" in path else settings.skill_max_package_bytes) + mib
            if multipart
            else 32 * mib
        )
        body = bytearray()
        while True:
            event = await receive()
            if event["type"] == "http.disconnect":
                return
            chunk = event.get("body", b"")
            if len(body) + len(chunk) > limit:
                await JSONResponse(
                    {"code": "request_too_large", "message": "요청 용량을 줄여 주세요."}, 413
                )(scope, receive, send)
                return
            body.extend(chunk)
            if not event.get("more_body"):
                break
        sent = False

        async def replay() -> Message:
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)
