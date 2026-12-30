"""Agent detail/list/summary responses per access mode (plan 9.1, 10.3, S20).

``AUTHZ_MODE=legacy`` returns exactly the pre-P3 bodies with the same queries.
Shadow mode answers with the legacy owner rows and adds ``my_permissions`` (legacy
answer, shadow-sampled). Enforce mode lists grant candidates confirmed by OpenFGA
and serves runners without ``can_view_config`` an ``AgentRunnerView``.
Favorites: owners keep ``agents.is_favorite`` (source of truth until P8); everybody
else reads and writes only their own ``agent_user_preferences`` row.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import NamedTuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.agent_access import (
    access_level,
    agents_permissions,
    candidate_agent_ids,
    is_owner,
    owner_context,
    require_agent,
    visible_agent_ids,
)
from app.authz.agent_owner_settings import OWNER_SETTINGS
from app.authz.agent_preference_scope import favorites_of
from app.authz.agent_projection_scope import (
    AgentPresentation,
    load_agent_presentation,
    personal_agent_activity_scope,
)
from app.authz.agent_unseen_policy import shown_policy
from app.authz.moldy_scope import has_managed_chat, unmanaged_agent
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.runtime import runtime_authz
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.error_codes import agent_not_found
from app.exceptions import AppError
from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD, Agent
from app.models.conversation import Conversation
from app.models.model import Model
from app.schemas.agent import AgentResponse, AgentSummaryResponse
from app.schemas.agent_access import (
    AgentAccessResponse,
    AgentDetail,
    AgentListItem,
    AgentRunnerView,
    AgentSummaryAccessResponse,
    AgentSummaryItem,
)
from app.services import agent_preferences, agent_query_service, agent_update_service
from app.services.agent_query_service import _selectin_agent

ToResponse = Callable[[Agent], AgentResponse]


def _base(to_response: ToResponse, presentation: AgentPresentation) -> AgentResponse:
    return to_response(presentation.agent).model_copy(
        update={"unread_count": presentation.unread_count}
    )


async def _without_deleted_fallbacks(db: AsyncSession, base: AgentResponse) -> AgentResponse:
    """The fallback models a run can use: it passes over deleted ones and a save refuses them."""
    if not base.model_fallback_ids:
        return base
    found = set(await db.scalars(select(Model.id).where(Model.id.in_(base.model_fallback_ids))))
    return base.model_copy(
        update={"model_fallback_ids": [i for i in base.model_fallback_ids if i in found]}
    )


async def _favorites(
    db: AsyncSession, ctx: OrgContext, agents: Sequence[Agent]
) -> dict[uuid.UUID, bool]:
    viewer = [a.id for a in agents if not is_owner(a, ctx)]
    stored = await favorites_of(db, ctx.user_id, viewer)
    return {a.id: a.is_favorite if is_owner(a, ctx) else stored.get(a.id, False) for a in agents}


async def _permissions(
    authz: AuthzService, ctx: OrgContext, agents: Sequence[Agent]
) -> dict[uuid.UUID, list[str]]:
    return await agents_permissions(authz, ctx, [(a.id, is_owner(a, ctx)) for a in agents])


def _access_item(
    base: AgentResponse, agent: Agent, perms: list[str], favorite: bool, **links: object
) -> AgentAccessResponse | AgentRunnerView:
    if "can_view_config" in perms:
        if runtime_authz().mode == "enforce":
            base = _shown_policies(base)
        fields = base.model_dump() | {"is_favorite": favorite, "my_permissions": perms} | links
        return AgentAccessResponse.model_validate(fields)
    return AgentRunnerView(
        id=base.id,
        name=base.name,
        description=base.description,
        image_url=base.image_url,
        opener_questions=base.opener_questions,
        owner_id=agent.user_id,
        is_favorite=favorite,
        unread_count=base.unread_count,
        my_level=access_level(perms),
        my_permissions=perms,
    )


def _shown_policies(base: AgentResponse) -> AgentResponse:
    """The policies without the settings of links this answer does not show."""
    shown = {row.id for row in (*base.tools, *base.mcp_tools, *base.skills, *base.sub_agents)}
    names = ("runtime_policy", "runtime_policy_effective")
    return base.model_copy(update={n: shown_policy(getattr(base, n), shown) for n in names})


async def _shared_presentation(
    db: AsyncSession, ctx: OrgContext, agent: Agent, *, with_shared: bool = True
) -> AgentPresentation:
    presentation = await load_agent_presentation(
        db, agent.id, owner_context(agent), viewer=ctx, with_shared=with_shared
    )
    if presentation is None:
        raise agent_not_found()
    return presentation


async def authorized_agent(
    db: AsyncSession,
    authz: AuthzService,
    ctx: OrgContext,
    agent_id: uuid.UUID,
    permission: str,
    *,
    not_found: AppError | None = None,
) -> Agent:
    """``RES(agent, permission)`` for mutations; legacy answer = the owner-scoped row."""
    legacy = await agent_query_service.get_agent(db, agent_id, ctx)
    return await require_agent(
        db,
        authz,
        ctx,
        agent_id,
        permission,
        legacy=legacy,
        not_found=not_found or agent_not_found(),
        options=_selectin_agent(),
    )


async def toggle_favorite(db: AsyncSession, ctx: OrgContext, agent: Agent) -> tuple[Agent, bool]:
    """Owner: the legacy column; shared viewer: only their own preference row."""
    if is_owner(agent, ctx):
        updated = await agent_update_service.toggle_favorite(db, agent, ctx)
        return updated, updated.is_favorite
    return agent, await agent_preferences.toggle_viewer_favorite(db, ctx.user_id, agent)


async def present_agent(
    db: AsyncSession,
    authz: AuthzService,
    ctx: OrgContext,
    agent_id: uuid.UUID,
    to_response: ToResponse,
) -> AgentDetail:
    """``GET /api/agents/{id}`` (``RES(agent, can_run)``) and mutation responses."""
    presentation = await agent_query_service.get_agent_projection(db, agent_id, ctx)
    legacy = presentation.agent if presentation is not None else None
    row = await require_agent(
        db, authz, ctx, agent_id, "can_run", legacy=legacy, not_found=agent_not_found()
    )
    if row.is_moldy_managed:
        if not is_owner(row, ctx) or not await has_managed_chat(db, ctx, row.id):
            raise agent_not_found()
        return AgentRunnerView(
            id=row.id,
            moldy_home=True,
            name=row.name,
            owner_id=row.user_id,
            my_level=access_level(["can_run"]),
            my_permissions=["can_run"],
        )
    if presentation is None:
        presentation = await _shared_presentation(db, ctx, row)
    base = await _without_deleted_fallbacks(db, _base(to_response, presentation))
    owns_connection = is_owner(row, ctx)
    base = base.model_copy(
        update={
            "can_manage_model_connection": owns_connection,
            "llm_credential_id": row.llm_credential_id if owns_connection else None,
        }
    )
    if authz.mode == "legacy":
        return base
    favorite = (await _favorites(db, ctx, [row]))[row.id]
    perms = (await _permissions(authz, ctx, [row]))[row.id]
    if "can_edit" not in perms:
        base = base.model_copy(update={"can_manage_model_connection": False})
    return _access_item(
        base,
        row,
        perms,
        favorite,
        owner_only_settings=[] if owns_connection else list(OWNER_SETTINGS),
        owner_model_connected=(
            "can_edit" in perms and not owns_connection and row.llm_credential_id is not None
        ),
        **_link_fields(presentation),
    )


def _link_fields(presentation: AgentPresentation) -> dict[str, object]:
    """Which shown links were shared with the viewer, and how many they cannot see."""
    view = presentation.links
    if view is None:
        return {}
    beyond = frozenset[uuid.UUID]().union(*view.shared.values())
    return {
        "shared_link_ids": sorted(beyond - view.mine),
        "hidden_links": {kind: len(ids) for kind, ids in view.hidden.items() if ids},
    }


async def list_agent_views(
    db: AsyncSession,
    authz: AuthzService,
    ctx: OrgContext,
    legacy: Sequence[Agent],
    to_response: ToResponse,
) -> list[AgentListItem]:
    """``GET /api/agents`` outside legacy mode: owned rows first, then shared ones."""
    owned = {agent.id: agent for agent in legacy}
    shared_ids = [i for i in await candidate_agent_ids(db, ctx) if i not in owned]
    kept = await visible_agent_ids(authz, ctx, [*owned, *shared_ids], legacy=list(owned))
    shared_kept = [i for i in kept if i not in owned]
    shared = {a.id: a for a in await db.scalars(select(Agent).where(Agent.id.in_(shared_kept)))}
    rows = [owned.get(i) or shared[i] for i in kept]
    favorites = await _favorites(db, ctx, rows)
    perms = await _permissions(authz, ctx, rows)
    items: list[AgentListItem] = []
    for row in rows:
        if row.id in owned:
            base = to_response(row)
        else:
            presentation = await _shared_presentation(db, ctx, row, with_shared=False)
            base = _base(to_response, presentation)
        items.append(_access_item(base, row, perms[row.id], favorites[row.id]))
    return items


class AgentSearchEntry(NamedTuple):
    id: uuid.UUID
    name: str
    description: str | None
    updated_at: datetime
    last_used_at: datetime | None


async def search_entries(
    db: AsyncSession,
    authz: AuthzService,
    ctx: OrgContext,
    priority: Callable[[AgentSearchEntry], tuple[int, float] | None],
    needed: int | None,
) -> list[AgentSearchEntry]:
    """Check enough ranked matches to fill the visible page, including its lookahead."""
    await require_private_actor(db, ctx)
    scope = (
        private_scope_predicate(Agent, ctx)
        if authz.mode == "legacy"
        else Agent.id.in_(await candidate_agent_ids(db, ctx))
    )
    activity = (
        select(Conversation.agent_id, func.max(Conversation.last_activity_at).label("last_used_at"))
        .where(personal_agent_activity_scope(ctx))
        .group_by(Conversation.agent_id)
        .subquery()
    )
    rows = await db.execute(
        select(
            Agent.id,
            Agent.user_id,
            Agent.name,
            Agent.description,
            Agent.updated_at,
            activity.c.last_used_at,
        )
        .outerjoin(activity, Agent.id == activity.c.agent_id)
        .where(
            scope,
            Agent.tenant_id == ctx.tenant_id,
            Agent.org_id == ctx.org_id,
            Agent.runtime_profile == AGENT_RUNTIME_PROFILE_STANDARD,
            Agent.archived_at.is_(None),
            unmanaged_agent(),
            Agent.status == "active",
        )
    )
    entries: dict[uuid.UUID, AgentSearchEntry] = {}
    ordering: dict[uuid.UUID, tuple[int, float, uuid.UUID]] = {}
    owned: set[uuid.UUID] = set()
    for key, owner, label, description, changed, used in rows:
        entry = AgentSearchEntry(key, label, description, changed, used)
        order = priority(entry)
        if order is None:
            continue
        entries[key] = entry
        ordering[key] = (*order, key)
        if owner == ctx.user_id:
            owned.add(key)
    if authz.mode == "legacy":
        return list(entries.values())
    if needed and authz.enforces("agent") and len(entries) > 2 * needed:
        ranked = sorted(entries, key=ordering.__getitem__)[: 2 * needed]
        visible = await visible_agent_ids(
            authz, ctx, ranked, legacy=[k for k in ranked if k in owned]
        )
        if len(visible) >= needed:
            return [entries[key] for key in visible[:needed]]
    visible = await visible_agent_ids(authz, ctx, list(entries), legacy=list(owned))
    return [entries[key] for key in visible]


async def list_summary_views(
    db: AsyncSession,
    authz: AuthzService,
    ctx: OrgContext,
    legacy: Sequence[dict],
) -> list[AgentSummaryItem]:
    """``GET /api/agents/summary`` outside legacy mode, with ``my_permissions``."""
    owned = [row["id"] for row in legacy]
    owned_ids = set(owned)
    shared_ids = [i for i in await candidate_agent_ids(db, ctx) if i not in owned_ids]
    kept = await visible_agent_ids(authz, ctx, [*owned, *shared_ids], legacy=owned)
    rows: Sequence[dict] = legacy
    if authz.enforces("agent"):
        rows = await agent_query_service.list_agent_summaries(
            db, ctx, agent_scope=Agent.id.in_(kept)
        )
    allowed = set(kept)
    rows = [row for row in rows if row["id"] in allowed]
    ids = [row["id"] for row in rows]
    agents = {a.id: a for a in await db.scalars(select(Agent).where(Agent.id.in_(ids)))}
    ordered = [agents[i] for i in ids]
    favorites = await _favorites(db, ctx, ordered)
    perms = await _permissions(authz, ctx, ordered)
    items: list[AgentSummaryItem] = []
    for row in rows:
        fields = AgentSummaryResponse.model_validate(row).model_dump()
        fields |= {"is_favorite": favorites[row["id"]], "my_permissions": perms[row["id"]]}
        items.append(AgentSummaryAccessResponse.model_validate(fields))
    return items
