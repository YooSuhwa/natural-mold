"""Admit each OpenAI moderation request under the room actor's current authority."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Never

if TYPE_CHECKING:
    from uuid import UUID

    from openai import AsyncOpenAI, OpenAI
    from openai.resources.moderations import AsyncModerations
    from openai.types import ModerationCreateResponse

    from app.agent_runtime.room_auxiliary_models import RoomAuxiliaryRoute
    from app.agent_runtime.room_call_guard import RoomCallGuard


class _SyncModerations:
    def create(self, *, input: str, model: str) -> Never:
        raise PermissionError("room_model_requires_async_admission")


@dataclass(frozen=True, slots=True)
class _AsyncModerations:
    endpoint: AsyncModerations
    guard: RoomCallGuard
    model_id: UUID
    model_name: str
    route: RoomAuxiliaryRoute | None

    async def create(self, *, input: str, model: str) -> ModerationCreateResponse:
        if model != self.model_name:
            raise PermissionError("room_moderation_model_changed")
        if self.route is None:
            await self.guard.verify(before_model=True, model_id=self.model_id, unmetered=True)
        else:
            await self.guard.verify(
                before_model=True,
                model_id=self.model_id,
                auxiliary_model=self.route,
                unmetered=True,
            )
        return await self.endpoint.create(input=input, model=model)


@dataclass(frozen=True, slots=True)
class _Client[Resource]:
    moderations: Resource


def room_moderation_clients(
    client: OpenAI,
    async_client: AsyncOpenAI,
    room_guard: RoomCallGuard,
    *,
    model_id: UUID,
    route: RoomAuxiliaryRoute | None,
    model_name: str,
) -> tuple[_Client[_SyncModerations], _Client[_AsyncModerations]]:
    """Expose just the moderation method used by the installed LangChain middleware."""
    # The shared SDK client retains its retry policy for private conversations.
    endpoint = async_client.with_options(max_retries=0).moderations
    return _Client(_SyncModerations()), _Client(
        _AsyncModerations(endpoint, room_guard, model_id, model_name, route)
    )
