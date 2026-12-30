"""The one part of the shared checkpointer that a prepared run may still read: its own main chat.

Whether an earlier turn may be shown is decided each time it is shown, and only the stored branch
tells which run wrote a message. ``own_history`` opens that branch, and the earlier main chats it
continues, for the reads inside it. Nothing can be written through it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_hydration_guard import active_lease_run
from app.database import TenantScoped

if TYPE_CHECKING:
    from app.agent_runtime.checkpointer import ThreadReader

_reading: ContextVar[bool] = ContextVar("moldy_own_history", default=False)


@contextmanager
def own_history() -> Iterator[None]:
    token = _reading.set(True)
    try:
        yield
    finally:
        _reading.reset(token)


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
