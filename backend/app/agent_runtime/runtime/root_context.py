"""A user-role context message for the root model call, outside graph state."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any, ClassVar

from langchain.agents.middleware import AgentMiddleware, ModelRequest
from langchain_core.messages import AnyMessage, HumanMessage

from app.conversation_gate.decisions import GateReason, GateRejected

if TYPE_CHECKING:
    from app.agent_runtime.runtime_config import AgentConfig


def with_context(messages: Sequence[AnyMessage], block: str, name: str) -> list[AnyMessage]:
    result = list(messages)
    note = HumanMessage(content=block, name=name)
    for index in range(len(result) - 1, -1, -1):
        if isinstance(result[index], HumanMessage):
            result.insert(index, note)
            return result
    result.append(note)
    return result


class RootContextMiddleware(AgentMiddleware):
    message_name: ClassVar[str]

    def __init__(self, block: str) -> None:
        super().__init__()
        self.block = block

    def _request(self, request: ModelRequest) -> ModelRequest:
        return request.override(
            messages=with_context(request.messages, self.block, self.message_name)
        )

    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Any]) -> Any:
        return handler(self._request(request))

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        return await handler(self._request(request))


class RoomInstructionMiddleware(RootContextMiddleware):
    message_name = "moldy_room_instructions"

    @classmethod
    def for_config(cls, cfg: AgentConfig) -> tuple[RoomInstructionMiddleware, ...]:
        room = cfg.room_execution
        if room is None or cfg.agent_id != str(room.agent_id):
            return ()
        # A server-verified collaboration step has its own directions even in a new room.
        if room.instruction_version_id is None:
            if not cfg.room_instructions:
                return ()
            from app.conversation_gate.room_instructions import BUILTIN_DIRECTIONS

            if cfg.room_instructions not in BUILTIN_DIRECTIONS:
                raise GateRejected(GateReason.INVALID_ADMISSION)
        if not cfg.room_text_only or not cfg.room_instructions:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        return (cls(cfg.room_instructions),)
