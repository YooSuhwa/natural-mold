"""The last step before Claude: where the request is cached, and which thinking still fits it.

Deep Agents would mark the end of the system text, which holds the chat's own part, and the top
level of the request, which a gateway may ignore. Both marks are replaced here. Stored messages
have none. Thinking is checked on what is then sent, as Claude does.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool

from app.agent_runtime.claude_cache_marks import (
    MARK,
    NOTICE_NAME,
    marked_ends,
    system_layers,
    text_blocks,
)
from app.agent_runtime.runtime.kept_thinking import (
    astamped,
    awith_fitting_thinking,
    is_claude,
    stamped,
    with_fitting_thinking,
)


def _told(message: AnyMessage) -> list[Any] | None:
    if isinstance(message, AIMessage):
        return None
    if message.name == NOTICE_NAME or not isinstance(message, HumanMessage | ToolMessage):
        return []
    return text_blocks(message.content)


def _marked_tools(tools: list[Any]) -> list[Any]:
    if not tools or not isinstance(last := tools[-1], BaseTool):
        return tools
    return [*tools[:-1], last.model_copy(update={"extras": {**(last.extras or {}), **MARK}})]


def with_cache_marks(request: ModelRequest) -> ModelRequest:
    """``request`` to Claude with its four marks and no other."""
    if not is_claude(request):
        return request
    turns = [_told(message) for message in request.messages]
    sent = {at: blocks for at, blocks in enumerate(turns) if blocks}
    sent |= marked_ends(turns, {"text", "image"})
    system = request.system_message
    return request.override(
        messages=[
            message.model_copy(update={"content": sent[at]}) if at in sent else message
            for at, message in enumerate(request.messages)
        ],
        system_message=system and SystemMessage(content=system_layers(system.content)),
        tools=_marked_tools(request.tools),
        model_settings={
            key: value for key, value in request.model_settings.items() if key != "cache_control"
        },
    )


def send_layers(request: ModelRequest, send: Callable[[ModelRequest], Any]) -> ModelResponse:
    request, before = with_fitting_thinking(with_cache_marks(request))
    return stamped(send(request), request, before)


async def asend_layers(
    request: ModelRequest, send: Callable[[ModelRequest], Awaitable[Any]]
) -> ModelResponse:
    request, before = await awith_fitting_thinking(with_cache_marks(request))
    return await astamped(await send(request), request, before)


__all__ = ["asend_layers", "send_layers", "with_cache_marks"]
