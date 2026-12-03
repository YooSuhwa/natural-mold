"""Transport contracts for the web conversation and company policy write routes."""

from fastapi import HTTPException
from fastapi.routing import APIRoute
from pydantic import BaseModel, JsonValue
from starlette.types import Message, Receive, Scope, Send

from app.config import settings
from app.security.conversation_access_log import AG_UI_ROOT, COMPANY_POLICY, COMPANY_PREVIEW

AG_UI_SUBMIT = AG_UI_ROOT + "/runs"
ROOM_COMMAND = "/api/rooms/{room_id}/commands"


class ConversationError(BaseModel):
    code: str
    message: str
    details: list[dict[str, JsonValue]] | dict[str, JsonValue] | None = None


class ConversationErrorResponse(BaseModel):
    error: ConversationError


class BoundedConversationJsonRoute(APIRoute):
    """Count actual ASGI body bytes before FastAPI decodes the JSON envelope."""

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        limit = None
        if self.path_format == AG_UI_SUBMIT and scope["method"] == "POST":
            limit = settings.conversation_gate_ag_ui_max_bytes
            if limit is None and settings.conversation_gate_web_enabled:
                limit = 1024 * 1024
        elif self.path_format == ROOM_COMMAND and scope["method"] == "POST":
            limit = settings.conversation_gate_ag_ui_max_bytes or 1024 * 1024
        elif (scope["method"], self.path_format) in {
            ("PUT", COMPANY_POLICY),
            ("POST", COMPANY_PREVIEW),
        }:
            limit = 16 * 1024
        if limit is None:
            await super().handle(scope, receive, send)
            return

        remaining = limit

        async def limited_receive() -> Message:
            nonlocal remaining
            message = await receive()
            if message["type"] == "http.request":
                remaining -= len(message.get("body", b""))
                if remaining < 0:
                    raise HTTPException(status_code=413, detail="Request body is too large")
            return message

        await super().handle(scope, limited_receive, send)
