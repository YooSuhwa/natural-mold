"""The one part of the shared checkpointer that a prepared run may still read: its own main chat.

Whether an earlier turn may be shown is decided each time it is shown, and only the stored branch
tells which run wrote a message. ``own_history`` opens that branch, and the earlier main chats it
continues, for the reads inside it. Nothing can be written through it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_hydration_guard import HydrationDeniedError, active_lease_run
from app.database import TenantScoped

_reading: ContextVar[bool] = ContextVar("moldy_own_history", default=False)


@contextmanager
def own_history() -> Iterator[None]:
    token = _reading.set(True)
    try:
        yield
    finally:
        _reading.reset(token)


class ThreadReader:
    """The committed checkpoints of one conversation thread."""

    def __init__(self, saver: BaseCheckpointSaver[Any], thread_id: str) -> None:
        self._saver = saver
        self._thread_id = thread_id

    def _own(self, config: RunnableConfig | None) -> RunnableConfig:
        if config is None or config.get("configurable", {}).get("thread_id") != self._thread_id:
            raise HydrationDeniedError("other_thread")
        return config

    def alist(self, config: RunnableConfig | None, **limits: Any) -> AsyncIterator[CheckpointTuple]:
        return self._saver.alist(self._own(config), **limits)

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await self._saver.aget_tuple(self._own(config))

    async def aget_delta_channel_history(self, *, config: RunnableConfig, channels: Any) -> Any:
        return await self._saver.aget_delta_channel_history(
            config=self._own(config), channels=channels
        )


async def own_thread(db: AsyncSession, thread_id: str, ctx: TenantScoped) -> ThreadReader | None:
    """The reader of a thread whose company and owner ``ctx`` was checked against."""
    from app.agent_runtime.checkpointer import committed_thread
    from app.authz.moldy_lineage import predecessors
    from app.chat_recovery.fence import current_run_fence

    fence = current_run_fence()
    if not _reading.get() or fence is None or active_lease_run() != str(fence.run_id):
        return None
    owner = fence.tenant
    if (getattr(ctx, "org_id", None), ctx.tenant_id, ctx.user_id) != (
        owner.org_id,
        owner.tenant_id,
        owner.user_id,
    ):
        return None
    if UUID(thread_id) != fence.conversation_id:
        earlier = await db.scalars(predecessors(owner, fence.conversation_id))
        if UUID(thread_id) not in {main.execution_conversation_id for main in earlier}:
            return None
    return committed_thread(thread_id)
