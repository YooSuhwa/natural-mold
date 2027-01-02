"""User-role context messages for the root model call, outside graph state."""

from __future__ import annotations

from typing import TYPE_CHECKING

from langchain.agents.middleware import ModelRequest

from app.agent_runtime.runtime.placed_context import RootContextMiddleware, put_back, still_told
from app.conversation_gate.decisions import GateReason, GateRejected

if TYPE_CHECKING:
    from app.agent_runtime.runtime_config import AgentConfig


class RegenerationNoteMiddleware(RootContextMiddleware):
    """What to do differently in the answer that is written again. Only this run sends it, and
    it leaves with its question when a summary replaces that."""

    message_name = "moldy_regeneration"

    def _request(self, request: ModelRequest) -> ModelRequest:
        placed = [item for item in still_told(request, self._placed) if item[0]]
        return put_back(request, placed, self.message_name)


class RoomDateMiddleware(RootContextMiddleware):
    """When each question of a Room chat came in: most Room agents have no date tool."""

    message_name = "moldy_room_date"


class RoomInstructionMiddleware(RootContextMiddleware):
    message_name = "moldy_room_instructions"

    @classmethod
    def for_config(cls, cfg: AgentConfig) -> tuple[RoomInstructionMiddleware, ...]:
        room = cfg.room_execution
        if room is None or cfg.agent_id != str(room.agent_id):
            return ()
        if room.instruction_version_id is None:
            if not cfg.room_instructions:
                earlier = cfg.room_instructions_placed if cfg.room_text_only else ()
                return (cls(None, earlier),) if earlier else ()
            from app.conversation_gate.room_instructions import BUILTIN_DIRECTIONS

            if cfg.room_instructions not in BUILTIN_DIRECTIONS:
                raise GateRejected(GateReason.INVALID_ADMISSION)
        if not cfg.room_text_only or not cfg.room_instructions:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        return (cls(cfg.room_instructions, cfg.room_instructions_placed),)


def room_context(cfg: AgentConfig) -> tuple[RootContextMiddleware, ...]:
    """What a Room run is told, and when each question came in, right in front of it."""
    dates = (RoomDateMiddleware(None, cfg.room_dates),) if cfg.room_dates else ()
    return (*RoomInstructionMiddleware.for_config(cfg), *dates)
