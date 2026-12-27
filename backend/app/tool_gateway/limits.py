"""Reserve a dispatch in the database before an executor can contact its destination."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.approvals import emergency
from app.authz import tool_blocks
from app.database import SessionTenant, metadata_sessions, tenant_session
from app.models.emergency_stop import EmergencyStop
from app.models.resource_policy import ResourcePolicy, ToolCallWindow
from app.tool_gateway.contracts import PreparedCall, ToolCallContext

logger = logging.getLogger(__name__)


async def reserve_window(
    db: AsyncSession, tenant_id: UUID, user_id: UUID, key: str, limit: int
) -> bool:
    """The caller owns this short transaction. All workers use the database clock."""
    window = ToolCallWindow
    updates = {"calls": window.calls + 1}
    if db.get_bind().dialect.name == "postgresql":
        statement = (
            postgresql.insert(window)
            .values(
                tenant_id=tenant_id,
                user_id=user_id,
                resource_key=key,
                minute=func.date_trunc("minute", func.now()),
                calls=1,
            )
            .on_conflict_do_update(
                constraint="pk_tool_call_windows", set_=updates, where=window.calls < limit
            )
            .returning(window.calls)
        )
    else:
        statement = (
            sqlite.insert(window)
            .values(
                tenant_id=tenant_id,
                user_id=user_id,
                resource_key=key,
                minute=datetime.now(UTC).replace(second=0, microsecond=0),
                calls=1,
            )
            .on_conflict_do_update(
                index_elements=[
                    window.tenant_id,
                    window.user_id,
                    window.resource_key,
                    window.minute,
                ],
                set_=updates,
                where=window.calls < limit,
            )
            .returning(window.calls)
        )
    return await db.scalar(statement) is not None


async def _limit(db: AsyncSession, actor: SessionTenant, key: str) -> int | str | None:
    stopped = select(EmergencyStop.id).where(
        EmergencyStop.tenant_id == actor.tenant_id,
        EmergencyStop.status == "active",
        EmergencyStop.scope_type == "tool",
        EmergencyStop.scope_id == uuid5(NAMESPACE_URL, key),
    )
    configured = select(ResourcePolicy.max_calls_per_minute).where(
        ResourcePolicy.tenant_id == actor.tenant_id,
        ResourcePolicy.org_id.is_(None),
        ResourcePolicy.resource_key == key,
    )
    blocked, maximum = (
        await db.execute(select(stopped.exists(), configured.scalar_subquery()))
    ).one()
    if blocked:
        return tool_blocks.STOPPED
    if maximum is None:
        return None
    if actor.user_id is None or maximum <= 0:
        return tool_blocks.UNKNOWN
    return maximum


@asynccontextmanager
async def _own_session(
    ctx: ToolCallContext, session: AsyncSession | None
) -> AsyncIterator[tuple[AsyncSession, SessionTenant]]:
    """A short transaction of its own on the caller's database."""
    actor = SessionTenant(UUID(str(ctx.tenant_id)), UUID(ctx.user_id) if ctx.user_id else None)
    bind = session.bind if session is not None else None
    if bind is None:
        own = tenant_session(actor, maker=emergency.async_session)
    else:
        engine = bind if isinstance(bind, AsyncEngine) else bind.engine
        own = tenant_session(actor, maker=metadata_sessions(engine))
    async with own as db:
        yield db, actor


async def dispatch_limit(
    ctx: ToolCallContext, call: PreparedCall, session: AsyncSession | None = None
) -> int | str | None:
    """Return a refusal or the limit to reserve once the call may be sent."""
    if not ctx.tenant_id:
        return None
    try:
        async with _own_session(ctx, session) as (db, actor):
            return await _limit(db, actor, call.descriptor.resource_key)
    except Exception:
        logger.warning("Tool call limit unavailable at dispatch")
        return tool_blocks.UNKNOWN


async def reserve_alone(
    ctx: ToolCallContext, call: PreparedCall, limit: int | None, session: AsyncSession | None
) -> str | None:
    """Count a call made outside a run. A run counts with its approval and receipt."""
    if limit is None:
        return None
    try:
        async with _own_session(ctx, session) as (db, actor):
            if actor.user_id is None:
                return tool_blocks.UNKNOWN
            key = call.descriptor.resource_key
            if not await reserve_window(db, actor.tenant_id, actor.user_id, key, limit):
                return "tool_rate_limited"
            await db.commit()
            return None
    except Exception:
        logger.warning("Tool call limit unavailable at dispatch")
        return tool_blocks.UNKNOWN
