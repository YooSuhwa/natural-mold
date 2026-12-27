"""Reopen the authority for each physical provider send, after any retry delay."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from app.agent_runtime.stream_retry_authority import check_stream_attempt
from app.agent_runtime.stream_retry_policy import stop_room_dispatch_retry

if TYPE_CHECKING:
    from app.agent_runtime.lease_bound_model import PermitOpener
    from app.agent_runtime.lease_dispatch_permit import DispatchPermit
    from app.agent_runtime.room_auxiliary_models import RoomAuxiliaryRoute
    from app.agent_runtime.room_call_guard import RoomCallGuard


@asynccontextmanager
async def ordinary_permit(*_args: Any, **_kwargs: Any) -> AsyncIterator[None]:
    await check_stream_attempt()
    yield


@dataclass(frozen=True, slots=True)
class RoomPermit:
    guard: RoomCallGuard
    model_id: UUID | None
    auxiliary_model: RoomAuxiliaryRoute | None = None

    @asynccontextmanager
    async def __call__(self, *_args: Any, **_kwargs: Any) -> AsyncIterator[None]:
        await check_stream_attempt()
        try:
            await self.guard.verify(
                before_model=True, model_id=self.model_id, auxiliary_model=self.auxiliary_model
            )
        except Exception as error:
            stop_room_dispatch_retry(error)
            raise
        yield


@dataclass(frozen=True, slots=True)
class LeasePermit:
    open_dispatch: PermitOpener

    @asynccontextmanager
    async def __call__(self, *args: Any, **kwargs: Any) -> AsyncIterator[DispatchPermit]:
        await check_stream_attempt(prepared=True)
        async with self.open_dispatch(*args, **kwargs) as permit:
            yield permit
