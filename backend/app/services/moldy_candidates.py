"""Build read-only results from the same authorized views used by each directory."""

import re
import unicodedata
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.agent_access import agent_object
from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.authz.principal import Principal
from app.authz.private_actor import require_private_actor
from app.authz.service import AuthzService
from app.authz.skill_access import visible_skills
from app.error_codes import conversation_not_found
from app.feature_settings import CHAT_PAST_CONVERSATIONS, MOLDY_MAIN, effective_setting
from app.schemas.moldy import CandidateKind, CandidatePage, CandidateSearch, MoldyCandidate
from app.services import agent_access_views, mcp_service, rooms, tool_service
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.chat.conversation_pages import list_global_conversations_page
from app.services.moldy_context import stale_context

KINDS: dict[str, set[CandidateKind]] = {
    "@": {"agent", "conversation", "skill"},
    "/": {"skill", "tool", "mcp_tool"},
    "+": {"agent", "conversation", "room", "skill", "tool", "mcp_tool"},
}


def normalized(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def rank(needle: str, label: str, subtitle: str | None) -> int | None:
    name = normalized(label)
    if not needle or needle == name:
        return 0
    if name.startswith(needle):
        return 1
    if needle in name or needle in normalized(subtitle or ""):
        return 2
    return None


_REQUEST_WORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "assistant",
        "agent",
        "agents",
        "conversation",
        "find",
        "for",
        "from",
        "helper",
        "in",
        "last",
        "me",
        "my",
        "of",
        "on",
        "please",
        "recent",
        "session",
        "show",
        "that",
        "the",
        "to",
        "was",
        "which",
        "who",
        "with",
        "그때",
        "그",
        "지난번",
        "지난",
        "최근",
        "저번",
        "내",
        "나의",
        "알려",
        "주는",
        "줘",
        "주세요",
        "해",
        "찾아",
        "찾아줘",
        "찾아주세요",
        "찾아줄래",
        "보여",
        "보여줘",
        "알려주는",
        "알려줘",
        "알려주세요",
        "담당",
        "담당하는",
        "담당했던",
        "맡은",
        "맡았던",
        "역할",
        "하는",
        "했던",
        "에이전트",
        "담당자",
        "도우미",
        "대화",
        "세션",
    ]
)


def search_terms(query: str) -> tuple[str, ...]:
    words = re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", query).casefold())
    if len(words) < 2:
        return ()
    terms = []
    for word in words:
        if word in _REQUEST_WORDS:
            continue
        if len(word) > 2 and word[-1] in "을를은는이가과와의":
            word = word[:-1]
        if word not in _REQUEST_WORDS:
            terms.append(word)
    return tuple(terms) if any(len(word) > 1 for word in terms) else ()


def contains_terms(terms: tuple[str, ...], text: str) -> bool:
    if not terms:
        return False
    value = normalized(text)
    return all(term in value for term in terms)


async def _descriptions(db: AsyncSession, ctx: OrgContext, conversation_id: UUID | None):
    from sqlalchemy import select

    from app.authz.moldy_references import reference_target
    from app.exceptions import AppError
    from app.models.skill import AgentSkillLink, Skill
    from app.schemas.chat_resource_context import ChatResourceReference
    from app.services.chat_resource_context_errors import (
        ResourceContextLimitError,
        ResourceContextNotFoundError,
    )
    from app.services.chat_resource_context_sources import (
        ResourceContextScope,
        load_skill_source,
    )

    target = await reference_target(db, ctx, conversation_id)
    if target is not None:
        scope = ResourceContextScope(ctx, *target)
        rows = await db.execute(
            select(AgentSkillLink.skill_id, Skill.updated_at)
            .join(Skill, Skill.id == AgentSkillLink.skill_id)
            .where(AgentSkillLink.agent_id == scope.agent_id)
        )
        for skill_id, updated in rows:
            try:
                source = await load_skill_source(
                    db, scope, ChatResourceReference(kind="skill", id=skill_id)
                )
            except (ResourceContextNotFoundError, ResourceContextLimitError):
                continue
            except AppError as exc:
                if exc.status not in (403, 404, 409, 422):
                    raise
                continue
            if source.description:
                yield skill_id, source.resolved_label, source.description, updated


async def _ordered(
    db: AsyncSession,
    ctx: OrgContext,
    authz: AuthzService,
    data: CandidateSearch,
    *,
    needed: int | None = None,
) -> list[MoldyCandidate]:
    await require_private_actor(db, ctx)
    if (await effective_setting(db, MOLDY_MAIN, ctx)).value is not True:
        raise conversation_not_found()
    if data.conversation_id:
        await require_private_conversation(db, data.conversation_id, ctx)
    needle = normalized(data.query)
    terms = search_terms(data.query) if data.trigger == "+" else ()
    topics = (
        terms[:-1]
        if terms[-1:] in (("정보",), ("information",)) and any(len(t) > 1 for t in terms[:-1])
        else ()
    )
    kinds = KINDS[data.trigger].intersection(data.kinds or KINDS[data.trigger])
    results: dict[tuple[str, UUID], tuple[int, float, MoldyCandidate]] = {}

    def priority(
        kind: CandidateKind,
        label: str | None,
        subtitle: str | None,
        recent: datetime,
        evidence: UUID | None,
    ) -> tuple[int, float] | None:
        if not label or not label.strip():
            return None
        score = rank(needle, label, subtitle)
        if (
            score is None
            and kind in ("agent", "conversation")
            and contains_terms(terms, label + " " + (subtitle or ""))
        ):
            score = 3
        if score is None and kind == "agent" and contains_terms(topics, subtitle or ""):
            score = 4
        if score is None and not evidence:
            return None
        if not recent.tzinfo:
            recent = recent.replace(tzinfo=UTC)
        return score if score is not None else 4, -recent.timestamp()

    def add(
        kind: CandidateKind,
        uid: UUID,
        label: str | None,
        subtitle: str | None,
        updated: datetime,
        url: str,
        *,
        used: datetime | None = None,
        evidence: UUID | None = None,
    ) -> None:
        order = priority(kind, label, subtitle, used or updated, evidence)
        if order is None or not label:
            return
        results[kind, uid] = (
            *order,
            MoldyCandidate(
                id=uid,
                kind=kind,
                label=label,
                subtitle=subtitle,
                revision=updated.isoformat(),
                url=url,
                evidence_ref=evidence,
            ),
        )

    recent_titles: dict[UUID, UUID] = {}
    if ("conversation" in kinds or ("agent" in kinds and needle)) and (
        await effective_setting(db, CHAT_PAST_CONVERSATIONS, ctx)
    ).value is True:
        cursor = None
        while True:
            conversations, cursor, more = await list_global_conversations_page(
                db, ctx, limit=100, cursor=cursor
            )
            for conv in conversations:
                if (
                    not conv.agent_id
                    or not conv.title
                    or conv.agent_lifecycle_state != "active"
                    or conv.id == data.conversation_id
                ):
                    continue
                if "conversation" in kinds:
                    add(
                        "conversation",
                        conv.id,
                        conv.title,
                        None,
                        conv.updated_at,
                        f"/agents/{conv.agent_id}/conversations/{conv.id}",
                        used=conv.last_activity_at,
                    )
                if needle and (
                    needle in normalized(conv.title) or contains_terms(terms, conv.title)
                ):
                    recent_titles.setdefault(conv.agent_id, conv.id)
            if not more or not cursor:
                break

    if "agent" in kinds:

        def agent_priority(entry: agent_access_views.AgentSearchEntry) -> tuple[int, float] | None:
            return priority(
                "agent",
                entry.name,
                entry.description,
                entry.last_used_at or entry.updated_at,
                recent_titles.get(entry.id),
            )

        for agent in await agent_access_views.search_entries(
            db, authz, ctx, agent_priority, needed
        ):
            add(
                "agent",
                agent.id,
                agent.name,
                agent.description,
                agent.updated_at,
                f"/agents/{agent.id}",
                used=agent.last_used_at,
                evidence=recent_titles.get(agent.id),
            )
    if "skill" in kinds and data.trigger == "@":
        async for key, label, description, updated in _descriptions(db, ctx, data.conversation_id):
            add("skill", key, label, description, updated, f"/skills/{key}")
    elif "skill" in kinds:
        for skill in await visible_skills(db, authz, ctx):
            add(
                "skill",
                skill.id,
                skill.name,
                skill.description,
                skill.updated_at,
                f"/skills/{skill.id}",
            )
    if "tool" in kinds:
        for tool in await tool_service.list_tools(db, ctx, authz=authz, enabled=True):
            add(
                "tool",
                tool.id,
                tool.name,
                tool.description,
                tool.updated_at,
                "/tools",
                used=tool.last_used_at,
            )
    if "mcp_tool" in kinds:
        for external, server in await mcp_service.list_all_tools(db, ctx, authz=authz):
            if external.enabled:
                add(
                    "mcp_tool",
                    external.id,
                    external.name,
                    server,
                    external.updated_at,
                    "/mcp-servers",
                )
    if "room" in kinds:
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
                limit=50,
                include_room_id=None,
            )
            for room in page.items:
                add(
                    "room",
                    room.id,
                    room.name,
                    room.purpose,
                    room.updated_at,
                    f"/projects/{room.id}",
                    used=room.last_activity_at,
                )
            if not page.has_more or not page.items:
                break
            offset += len(page.items)
    ordered = sorted(
        results.values(), key=lambda value: (value[0], value[1], value[2].id, value[2].kind)
    )
    return [row for _, _, row in ordered]


async def exact_targets(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService, kinds: set[CandidateKind]
) -> dict[tuple[str, UUID], MoldyCandidate]:
    if not kinds:
        return {}
    rows = await _ordered(
        db,
        ctx,
        authz,
        CandidateSearch(trigger="+", query="", kinds=list(kinds), intent_hint="view"),
    )
    return {(row.kind, row.id): row for row in rows}


async def search(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService, data: CandidateSearch
) -> CandidatePage:
    start = 0
    version = ""
    if data.cursor:
        version, _, position = data.cursor.partition(".")
        if (
            not position.isascii()
            or not position.isdigit()
            or not int(position)
            or int(position) % 20
        ):
            raise stale_context()
        start = int(position)
    end = start + 20
    ordered = await _ordered(db, ctx, authz, data, needed=end + 1)

    def signature(stop: int) -> str:
        """Bind each continuation to the complete visible prefix and the first row to follow it."""
        return ag_ui_request_digest(
            [
                str(ctx.tenant_id),
                str(ctx.org_id),
                str(ctx.user_id),
                data.model_dump(mode="json", exclude={"cursor"}),
                [
                    [row.kind, str(row.id), row.revision, str(row.evidence_ref)]
                    for row in ordered[: stop + 1]
                ],
            ]
        )

    if data.cursor and (start >= len(ordered) or version != signature(start)):
        raise stale_context()
    page = ordered[start:end]
    if data.trigger == "+" and data.conversation_id:
        from app.authz.moldy_documents import HASHES
        from app.config import settings
        from app.services.moldy_context import is_main_execution

        if settings.conversation_gate_web_enabled and await is_main_execution(
            db, ctx, data.conversation_id
        ):
            agents = [agent_object(row.id) for row in page if row.kind == "agent"]
            editable = await authz.filter_visible(
                Principal.for_user(ctx), "can_edit", agents, legacy=agents
            )
            for row in page:
                if row.kind == "agent" and agent_object(row.id) in editable:
                    row.allowed_intents.append("review_link")
                if row.kind == "mcp_tool" or (row.kind == "skill" and row.label not in HASHES):
                    row.allowed_intents.append("review_link")
    return CandidatePage(
        items=page,
        next_cursor=f"{signature(end)}.{end}" if end < len(ordered) else None,
    )
