from logging import getLogger

from anyio import CancelScope, fail_after
from anyio.lowlevel import checkpoint_if_cancelled
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.dependencies import CurrentUser, stream_session_is_current

logger = getLogger(__name__)


class StreamSessionMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        state = scope.setdefault("state", {})
        actor: CurrentUser | None = None
        ended = False

        async def guarded_send(message: Message) -> None:
            nonlocal actor, ended
            if ended:
                return
            if message["type"] == "http.response.start":
                content_type = Headers(scope=message).get("content-type", "")
                if content_type.partition(";")[0] == "text/event-stream":
                    current = state.get("current_user")
                    if isinstance(current, CurrentUser):
                        actor = current
            elif (
                actor is not None
                and message["type"] == "http.response.body"
                and message.get("body")
            ):
                try:
                    # Keep the session lookup and its rollback together on disconnect.
                    await checkpoint_if_cancelled()
                    with fail_after(2, shield=True):
                        current_session = await stream_session_is_current(request, actor)
                except (SQLAlchemyError, OSError) as error:
                    logger.warning("Stream session check unavailable: %s", type(error).__name__)
                    current_session = False
                await checkpoint_if_cancelled()
                if not current_session:
                    ended = True
                    await send({"type": "http.response.body", "body": b"", "more_body": False})
                    cancellation.cancel()
                    return
            await send(message)

        with CancelScope() as cancellation:
            await self.app(scope, receive, guarded_send)
