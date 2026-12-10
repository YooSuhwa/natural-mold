"""Detached Builder work derives scope from its persisted authorized session."""

from collections.abc import Callable
from hashlib import blake2b
from uuid import UUID

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.private_actor import PrivateResourceActor, resolve_private_actor
from app.authz.scoping import private_scope_predicate
from app.database import is_postgres, session_tenant
from app.error_codes import session_not_found
from app.exceptions import ConflictError
from app.models.builder_session import BuilderSession
from app.models.conversation import AGENT_BUILDER_SOURCE, Conversation


def private_builder_session(context: OrgContext) -> ColumnElement[bool]:
    bound_chat = select(Conversation.id).where(
        Conversation.id == BuilderSession.conversation_id,
        Conversation.id == BuilderSession.id,
        Conversation.source == AGENT_BUILDER_SOURCE,
        private_scope_predicate(Conversation, context),
    )
    return and_(
        private_scope_predicate(BuilderSession, context),
        or_(BuilderSession.conversation_id.is_(None), bound_chat.exists()),
    )


async def lock_builder_transport(db: AsyncSession, session_id: UUID) -> None:
    if not is_postgres(db):
        return
    key = int.from_bytes(
        blake2b(session_id.bytes, digest_size=8, person=b"moldy/builder").digest(), signed=True
    )
    if not await db.scalar(select(func.pg_try_advisory_xact_lock(key))):
        raise ConflictError("BUILDER_BUSY", "빌더 실행이 끝난 뒤 다시 시도해주세요.")


async def resolve_builder_actor(db: AsyncSession, session_id: UUID, user_id: UUID) -> OrgContext:
    session = (
        await db.execute(
            select(BuilderSession.user_id, BuilderSession.org_id, BuilderSession.tenant_id)
            .where(BuilderSession.id == session_id, BuilderSession.user_id == user_id)
            .execution_options(autoflush=False)
        )
    ).one_or_none()
    if session is None:
        raise session_not_found()
    return await resolve_private_actor(
        db,
        PrivateResourceActor(user_id=session[0], org_id=session[1], tenant_id=session[2]),
    )


async def builder_checkpointer[S](
    db: AsyncSession, session_id: UUID, user_id: UUID, *, saver: Callable[[], S]
) -> S:
    """Plan 8.8 / I-06: the checkpointer for ``user_id``'s builder thread, gated first.

    The thread id is the session id; the session row must belong to ``user_id`` in
    the company the DB session is bound to (unbound fails closed), else 404.
    """
    tenant_id = session_tenant(db)
    row = (
        await db.execute(
            select(BuilderSession.tenant_id, BuilderSession.user_id)
            .where(BuilderSession.id == session_id)
            .execution_options(autoflush=False)
        )
    ).one_or_none()
    if tenant_id is None or row is None or tuple(row) != (tenant_id, user_id):
        raise session_not_found()
    return saver()
