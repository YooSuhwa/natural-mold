from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.private_actor import private_actor_current_rows, require_private_actor
from app.authz.scoping import private_scope_predicate
from app.error_codes import conversation_not_found
from app.models.login_session import LoginSession
from app.models.moldy import MoldyPrivateSession, PrivateTextSlot


async def invalidate_private_tabs(db: AsyncSession, user_id: UUID, login_id: UUID | None) -> None:
    if login_id:
        await db.execute(
            update(LoginSession)
            .where(
                LoginSession.id == login_id,
                LoginSession.user_id == user_id,
                LoginSession.revoked_at.is_(None),
            )
            .values(private_epoch=LoginSession.private_epoch + 1)
        )


async def live_epoch(db: AsyncSession, ctx: OrgContext, login_id: UUID | None) -> int:
    await require_private_actor(db, ctx)
    if not login_id:
        raise conversation_not_found()
    epoch = await db.scalar(
        select(LoginSession.private_epoch)
        .where(
            LoginSession.id == login_id,
            LoginSession.user_id == ctx.user_id,
            LoginSession.revoked_at.is_(None),
            LoginSession.expires_at > datetime.now(UTC),
        )
        .with_for_update(read=True)
    )
    if epoch is None:
        raise conversation_not_found()
    return epoch


async def owned_tab(
    db: AsyncSession, ctx: OrgContext, login_id: UUID | None, uid: UUID
) -> MoldyPrivateSession:
    epoch = await live_epoch(db, ctx, login_id)
    row = await db.scalar(
        select(MoldyPrivateSession)
        .where(
            private_scope_predicate(MoldyPrivateSession, ctx),
            MoldyPrivateSession.login_id == login_id,
            MoldyPrivateSession.login_epoch == epoch,
            MoldyPrivateSession.id == uid,
            MoldyPrivateSession.expires_at > datetime.now(UTC),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not row or row.expires_at.replace(tzinfo=UTC) <= datetime.now(UTC):
        raise conversation_not_found()
    return row


async def purge_closed_tabs(db: AsyncSession, now: datetime) -> int:
    still_live = (
        select(LoginSession.id)
        .where(
            LoginSession.id == MoldyPrivateSession.login_id,
            LoginSession.user_id == MoldyPrivateSession.user_id,
            LoginSession.private_epoch == MoldyPrivateSession.login_epoch,
            LoginSession.revoked_at.is_(None),
            LoginSession.expires_at > now,
        )
        .exists()
    )
    expired = or_(
        MoldyPrivateSession.expires_at <= now,
        ~still_live,
        ~private_actor_current_rows(MoldyPrivateSession),
    )
    ids = list(
        await db.scalars(
            delete(MoldyPrivateSession)
            .where(expired)
            .returning(MoldyPrivateSession.id)
            .execution_options(synchronize_session=False)
        )
    )
    await db.execute(delete(PrivateTextSlot).where(PrivateTextSlot.expires_at <= now))
    await db.commit()
    return len(ids)
