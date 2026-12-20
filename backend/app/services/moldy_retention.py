"""Detach the private main address before removing a conversation."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate, same_private_scope
from app.models.conversation import Conversation
from app.models.message_attachment import MessageAttachment
from app.models.moldy import MoldyContext, MoldyProfile


async def lock_main_profile(
    db: AsyncSession, conversation_id: UUID, context: OrgContext | None = None
) -> MoldyProfile | None:
    query = select(MoldyProfile).where(
        (MoldyProfile.main_conversation_id == conversation_id)
        | select(MoldyContext.id)
        .where(
            MoldyContext.profile_id == MoldyProfile.id,
            same_private_scope(MoldyContext, MoldyProfile),
            MoldyContext.purpose == "main",
            MoldyContext.execution_conversation_id == conversation_id,
        )
        .exists()
    )
    if context is not None:
        query = query.where(private_scope_predicate(MoldyProfile, context))
    return await db.scalar(query.with_for_update().execution_options(populate_existing=True))


async def successor_rows(
    db: AsyncSession, profile: MoldyProfile | None, conversation: Conversation
) -> list[Conversation]:
    if not profile:
        return []
    from app.error_codes import conversation_not_found

    if (
        profile.main_conversation_id != conversation.id
        or profile.agent_id != conversation.agent_id
        or (profile.tenant_id, profile.org_id, profile.user_id)
        != (conversation.tenant_id, conversation.org_id, conversation.user_id)
    ):
        raise conversation_not_found()
    ids = set(
        await db.scalars(
            select(MoldyContext.execution_conversation_id).where(
                same_private_scope(MoldyContext, conversation),
                MoldyContext.profile_id == profile.id,
                MoldyContext.main_conversation_id == conversation.id,
                MoldyContext.main_generation == profile.main_generation,
                MoldyContext.purpose == "main",
                MoldyContext.execution_conversation_id != conversation.id,
            )
        )
    )
    if not ids:
        return []
    rows = list(
        await db.scalars(
            select(Conversation)
            .where(
                same_private_scope(Conversation, conversation),
                Conversation.agent_id == profile.agent_id,
                Conversation.id.in_(ids),
            )
            .order_by(Conversation.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if len(rows) != len(ids):
        raise conversation_not_found()
    return rows


async def pause_owned_briefings(db: AsyncSession, profile: MoldyProfile | None) -> bool:
    """The conversation is locked already. Do not wait on a claim holding a trigger first."""
    from app.authz.trigger_scope import personal_trigger_predicate
    from app.models.agent_trigger import AgentTrigger
    from app.services.moldy_briefings import (
        KEY,
        current_config,
        pause_for_confirmation,
        retire_pending_read,
    )

    if not profile or not profile.main_conversation_id:
        return True
    ctx = OrgContext(profile.org_id, profile.tenant_id, profile.user_id)
    query = select(AgentTrigger).where(
        personal_trigger_predicate(ctx),
        AgentTrigger.agent_id == profile.agent_id,
        AgentTrigger.trigger_type == "cron",
        AgentTrigger.status == "active",
        AgentTrigger.schedule_config[KEY]["profile"].as_string() == str(profile.id),
    )
    expected = set(await db.scalars(query.with_only_columns(AgentTrigger.id)))
    if not expected:
        return True
    loaded = list(
        await db.scalars(
            query.order_by(AgentTrigger.id)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
    )
    if {item.id for item in loaded} != expected:
        return False
    for item in loaded:
        if info := current_config(profile, item):
            await retire_pending_read(db, ctx, item)
            pause_for_confirmation(item, info)
    return True


async def release_main(
    db: AsyncSession, profile: MoldyProfile | None, conversation: Conversation
) -> None:
    if profile is None or profile.main_conversation_id != conversation.id:
        return
    await db.execute(
        delete(MoldyContext).where(
            same_private_scope(MoldyContext, conversation),
            MoldyContext.profile_id == profile.id,
            MoldyContext.main_conversation_id == conversation.id,
        )
    )
    profile.main_conversation_id = None
    profile.main_generation += 1
    profile.revision += 1
    await db.flush()


async def expire_drafts(db: AsyncSession, empty: ColumnElement[bool]) -> int:
    cutoff = datetime.now(UTC) - timedelta(hours=24)
    eligible = select(Conversation).where(
        empty,
        Conversation.last_activity_at <= cutoff,
        ~select(MessageAttachment.id)
        .where(MessageAttachment.conversation_id == Conversation.id)
        .exists(),
    )
    candidates = await db.execute(
        eligible.with_only_columns(MoldyProfile.id, Conversation.id)
        .select_from(Conversation)
        .join(
            MoldyProfile,
            (MoldyProfile.agent_id == Conversation.agent_id)
            & same_private_scope(MoldyProfile, Conversation),
        )
        .order_by(MoldyProfile.id, Conversation.id)
        .limit(500)
    )
    removed = 0
    for profile_id, cid in candidates:
        profile = await db.scalar(
            select(MoldyProfile)
            .where(MoldyProfile.id == profile_id)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        if profile is None:
            continue
        conversation = await db.scalar(
            eligible.where(
                Conversation.id == cid,
                Conversation.agent_id == profile.agent_id,
                same_private_scope(Conversation, profile),
            )
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        if conversation is None:
            continue
        if profile.main_conversation_id == conversation.id and not await pause_owned_briefings(
            db, profile
        ):
            continue
        await release_main(db, profile, conversation)
        await db.delete(conversation)
        await db.flush()
        removed += 1
    return removed
