"""Private session metadata ordered by actual execution rather than edits."""

from contextlib import suppress
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import current_authz
from app.authz.conversation_run_scope import run_parent_conversation_scope
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.scoping import private_scope_predicate
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import read_private_text_policy
from app.feature_settings import CHAT_PAST_CONVERSATIONS, effective_setting
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.moldy import MoldyContext
from app.services.analytics.metrics import resumed_web_turn, user_initiated
from app.services.moldy_candidates import exact_targets, normalized


def recent_query(ctx: OrgContext, ids: set[UUID]) -> Select:
    last = func.max(ConversationRun.started_at)
    return (
        select(Conversation.id, Conversation.agent_id, Conversation.title, last)
        .join_from(Conversation, ConversationRun, run_parent_conversation_scope())
        .where(
            private_scope_predicate(Conversation, ctx),
            Conversation.agent_id.in_(ids),
            Conversation.agent_lifecycle_state == "active",
            Conversation.source == "ui",
            ~select(MoldyContext.id)
            .where(MoldyContext.execution_conversation_id == Conversation.id)
            .exists(),
            or_(
                user_initiated(ConversationRun),
                and_(
                    ConversationRun.run_source == "CHAT",
                    ConversationRun.source == "chat",
                    ConversationRun.invoker_type.is_(None),
                    ConversationRun.metadata_json.is_(None),
                ),
            ),
            or_(
                ConversationRun.parent_run_id.is_(None),
                and_(ConversationRun.source == "resume", resumed_web_turn()),
            ),
            ConversationRun.started_at.is_not(None),
        )
        .group_by(Conversation.id, Conversation.agent_id, Conversation.title)
        .order_by(last.desc(), Conversation.id.desc())
    )


async def recent_sessions(
    db: AsyncSession,
    ctx: OrgContext,
    run: ConversationRun,
    picks: list[dict],
    *,
    keyword: str = "",
    since: datetime | None = None,
    as_of: datetime | None = None,
) -> dict:
    await require_private_actor(db, ctx)
    if (await effective_setting(db, CHAT_PAST_CONVERSATIONS, ctx)).value is not True:
        return {"unavailable": True}
    agents = await exact_targets(db, ctx, current_authz(), {"agent"})
    ids = {a.id for a in agents.values()}
    selected = {UUID(p["id"]) for p in picks if p["kind"] == "agent"}
    if selected:
        ids &= selected
    query = recent_query(ctx, ids).where(Conversation.id != run.conversation_id)
    if since:
        query = query.where(
            ConversationRun.started_at >= since.astimezone(UTC).replace(tzinfo=None)
        )
    if as_of:
        query = query.where(
            ConversationRun.started_at <= as_of.astimezone(UTC).replace(tzinfo=None)
        )

    policy = await read_private_text_policy(db, ctx.tenant_id)
    needle = normalized(keyword)
    by_name = set()
    exact = None
    if needle:
        with suppress(ValueError):
            exact = UUID(needle)
        if exact is not None:
            query = query.where(Conversation.id == exact)
        else:
            for agent in agents.values():
                if agent.id in ids and needle in normalized(agent.label):
                    label = await inspect_text(policy, agent.label, direction="egress")
                    if needle in normalized(label):
                        by_name.add(agent.id)
    else:
        query = query.limit(6)

    rows = []
    items = []
    result = await db.stream(query.execution_options(yield_per=64))
    try:
        async for row in result:
            cid, aid, title, at = row
            check_title = needle and exact is None and aid not in by_name
            if check_title and needle not in normalized(title or ""):
                continue
            safe = await inspect_text(policy, title, direction="egress") if title else None
            if check_title and needle not in normalized(safe or ""):
                continue
            rows.append(row)
            if len(rows) > 5:
                break
            items.append(
                {
                    "title": safe,
                    "url": f"/agents/{aid}/conversations/{cid}",
                    "started_at": at.replace(tzinfo=UTC).isoformat(),
                }
            )
    finally:
        await result.close()
    if needle:
        query = query.where(Conversation.id.in_([row[0] for row in rows]))
    if (
        (await effective_setting(db, CHAT_PAST_CONVERSATIONS, ctx)).value is not True
        or policy != await read_private_text_policy(db, ctx.tenant_id)
        or rows != (await db.execute(query)).all()
    ):
        return {"unavailable": True}
    current = await exact_targets(db, ctx, current_authz(), {"agent"})
    if any(current.get(("agent", aid)) != agents["agent", aid] for _, aid, _, _ in rows):
        return {"unavailable": True}
    return {"items": items, "more": len(rows) > 5}
