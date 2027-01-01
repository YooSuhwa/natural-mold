"""The agent's shared memo as the result of a read right after the first question.

Everyone who uses the agent may propose its text, so it stands neither in the instructions nor
in what the user says. Like a recalled memory it rides the model request only: the chat, its
screen, its summary and a shared link never have it. A memo that changed takes the same place,
and thinking that was written after the old one is left out like after any other change.

A Room offers no file tool and stops at a call that it did not offer, and the main chat keeps
only messages that it has stored. Both get the memo behind the instructions, framed as reference
material.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Final

from deepagents.middleware.memory import MemoryMiddleware
from langchain.agents.middleware import AgentMiddleware, ModelRequest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from app.agent_runtime.deepagents_private import _strip_html_comments
from app.agent_runtime.moldy_budget import is_main
from app.agent_runtime.runtime.model_response_content import with_instruction
from app.agent_runtime.runtime.placed_context import without_placed
from app.agent_runtime.runtime.shared_memo import SharedMemo, render_shared_memo_prompt

_CALL: Final = "sharedmem"
"""Nine letters or digits, the only IDs that some Mistral models take."""
_TOOL: Final = "read_file"


def is_shared_memo(message: BaseMessage) -> bool:
    """Whether ``message`` is half of the pair that carries the memo."""
    if isinstance(message, ToolMessage):
        return message.tool_call_id == _CALL
    return isinstance(message, AIMessage) and any(
        call["id"] == _CALL for call in message.tool_calls
    )


def _pair(memo: str) -> list[AIMessage | ToolMessage]:
    call = {"name": _TOOL, "args": {"file_path": "/shared_memo.md"}, "id": _CALL}
    return [
        AIMessage(content="", tool_calls=[{**call, "type": "tool_call"}]),
        ToolMessage(content=memo, tool_call_id=_CALL, name=_TOOL),
    ]


class SharedMemoMiddleware(AgentMiddleware):
    def __init__(self, memo: str = "") -> None:
        """``memo`` is what a governed run read. Without it Deep Agents has read the file."""
        super().__init__()
        self._memo = memo

    def _text(self, request: ModelRequest) -> str:
        files = request.state.get("memory_contents") or {}
        return self._memo or "\n\n".join(map(_strip_html_comments, files.values()))

    def _request(self, request: ModelRequest) -> ModelRequest:
        memo = self._text(request).strip()
        if not memo:
            return request
        asked = next((m for m in without_placed(request) if isinstance(m, HumanMessage)), None)
        reads = any(getattr(tool, "name", None) == _TOOL for tool in request.tools)
        if asked is None or not reads or is_main(request.tools):
            return with_instruction(
                request, f"\n{render_shared_memo_prompt(SharedMemo(True, memo))}"
            )
        at = next(at for at, message in enumerate(request.messages, 1) if message is asked)
        return request.override(
            messages=[*request.messages[:at], *_pair(memo), *request.messages[at:]]
        )

    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Any]) -> Any:
        return handler(self._request(request))

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        return await handler(self._request(request))


def place_shared_memo(stack: Sequence[Any], files: list[str] | None, backend: Any) -> list[Any]:
    """The memo behind every other step of the agent, as neither the summary nor a guardrail
    reads it. ``files`` holds it when the run is not governed."""
    placed = [item for item in stack if isinstance(item, SharedMemoMiddleware)]
    if files is not None:
        loads = MemoryMiddleware(backend=backend, sources=files, system_prompt=None)
        placed = [loads, SharedMemoMiddleware()]
    return [*(item for item in stack if not isinstance(item, SharedMemoMiddleware)), *placed]


__all__ = ["SharedMemoMiddleware", "is_shared_memo", "place_shared_memo"]
