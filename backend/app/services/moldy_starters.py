"""Offer only actions that have a current, readable source on the empty home."""

from collections.abc import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import service as approvals
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.service import AuthzService
from app.error_codes import conversation_not_found
from app.exceptions import AppError
from app.feature_settings import (
    CHAT_PAST_CONVERSATIONS,
    MOLDY_MAIN,
    PROJECTS_ROOMS,
    effective_setting,
)
from app.schemas.moldy import HomeStarters
from app.services import rooms
from app.services.moldy_candidates import exact_targets
from app.services.moldy_recent import recent_query
from app.services.moldy_sessions import profile_for


async def starters(db: AsyncSession, ctx: OrgContext, authz: AuthzService) -> HomeStarters:
    await require_private_actor(db, ctx)
    if (await effective_setting(db, MOLDY_MAIN, ctx)).value is not True:
        raise conversation_not_found()
    profile = await profile_for(db, ctx)
    if profile and profile.main_conversation_id:
        return HomeStarters()

    async def available(check: Callable[[], Awaitable[bool]]) -> bool:
        try:
            return await check()
        except DBAPIError:
            await db.rollback()
            return False
        except (AppError, TimeoutError):
            return False

    async def recent() -> bool:
        if (await effective_setting(db, CHAT_PAST_CONVERSATIONS, ctx)).value is not True:
            return False
        agents = await exact_targets(db, ctx, authz, {"agent"})
        if not agents:
            return False
        ids = {a.id for a in agents.values()}
        return bool(
            await db.scalar(select(recent_query(ctx, ids).order_by(None).limit(1).exists()))
        )

    async def projects() -> bool:
        if (await effective_setting(db, PROJECTS_ROOMS, ctx)).value is not True:
            return False
        offset = 0
        while True:
            page = await rooms.list_page(
                db,
                ctx,
                authz,
                search=None,
                archived=False,
                include_archived=False,
                offset=offset,
                limit=1 if offset == 0 else 50,
                include_room_id=None,
            )
            if any(room.name and room.name.strip() for room in page.items):
                return True
            if not page.items or not page.has_more:
                return False
            offset += len(page.items)

    async def pending() -> bool:
        return await approvals.pending_count(db, ctx) > 0

    return HomeStarters(
        recent=await available(recent),
        projects=await available(projects),
        pending=await available(pending),
    )
