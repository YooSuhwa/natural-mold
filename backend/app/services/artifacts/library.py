"""Artifact library queries (BE-S8 split).

Read-path CRUD: conversation/library listings, cursor pagination, favorites,
open/download counters, stats, soft delete, and the owned-artifact lookups.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.artifact_scope import private_artifact_predicate, readable_artifact_predicate
from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.authz.private_actor import (
    PrivateResourceActor,
    require_private_actor,
    resolve_private_actor,
)
from app.authz.published_conversation import PublishedConversationContext
from app.authz.scoping import private_scope_predicate
from app.models.conversation import Conversation
from app.models.conversation_artifact import ArtifactProposal, ArtifactVersion, ConversationArtifact
from app.models.message_event import MessageEvent
from app.schemas.artifact import (
    ArtifactKindStat,
    ArtifactLibraryPage,
    ArtifactLibraryStats,
    ArtifactSummary,
)
from app.services.artifacts.errors import ArtifactNotFoundError
from app.services.artifacts.summary import (
    _current_version,
    _summaries_from_artifacts,
    _summary_from_artifact,
    _summary_from_artifact_with_version,
)

LIBRARY_CURSOR_SEPARATOR = "|"


def _normalize_cursor_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _encode_library_cursor(artifact: ConversationArtifact) -> str:
    return f"{artifact.created_at.isoformat()}{LIBRARY_CURSOR_SEPARATOR}{artifact.id}"


def _decode_library_cursor(cursor: str) -> tuple[datetime, uuid.UUID | None] | None:
    if LIBRARY_CURSOR_SEPARATOR in cursor:
        raw_datetime, raw_id = cursor.rsplit(LIBRARY_CURSOR_SEPARATOR, 1)
        try:
            cursor_dt = _normalize_cursor_datetime(datetime.fromisoformat(raw_datetime))
            return cursor_dt, uuid.UUID(raw_id)
        except ValueError:
            return None
    try:
        return _normalize_cursor_datetime(datetime.fromisoformat(cursor)), None
    except ValueError:
        return None


async def list_conversation_artifacts(
    db: AsyncSession,
    *,
    context: OrgContext,
    conversation_id: uuid.UUID,
) -> list[ArtifactSummary]:
    await require_private_actor(db, context)
    local = ConversationArtifact.conversation_id == conversation_id
    visible = and_(local, await readable_artifact_predicate(db, context, local))
    if not isinstance(context, PublishedConversationContext):
        saved_here = (
            select(ArtifactProposal.id)
            .join(Conversation, Conversation.id == ArtifactProposal.target_id)
            .where(
                ArtifactProposal.target_id == conversation_id,
                ArtifactProposal.artifact_id == ConversationArtifact.id,
                ArtifactProposal.mode.in_(("edit", "restore")),
                ArtifactProposal.result.is_not(None),
                Conversation.source == "ui",
                private_scope_predicate(Conversation, context),
            )
            .correlate(ConversationArtifact)
            .exists()
        )
        visible = or_(visible, and_(private_artifact_predicate(context), saved_here))
    artifacts = (
        (
            await db.execute(
                select(ConversationArtifact)
                .where(
                    visible,
                    ConversationArtifact.status != "deleted",
                )
                .order_by(
                    ConversationArtifact.created_at.desc(),
                    ConversationArtifact.display_name.asc(),
                )
            )
        )
        .scalars()
        .all()
    )
    return await _conversation_cards(db, artifacts, conversation_id)


async def _conversation_cards(
    db: AsyncSession,
    artifacts: Sequence[ConversationArtifact],
    conversation_id: uuid.UUID,
    *,
    pins: dict[str, str] | None = None,
    original: bool = False,
    before: datetime | None = None,
) -> list[ArtifactSummary]:
    """Never follow another chat's edit when projecting an authorized card."""
    if not artifacts:
        return []
    owners = {a.id: a.conversation_id for a in artifacts}
    query = select(ArtifactVersion).where(ArtifactVersion.artifact_id.in_(owners))
    if before is not None:
        query = query.where(ArtifactVersion.created_at <= before)
    if pins is not None:
        query = query.where(
            ArtifactVersion.id.in_(
                [uuid.UUID(v) for k, v in pins.items() if uuid.UUID(k) in owners]
            )
        )
    saved = set()
    if not original and pins is None:
        results = await db.scalars(
            select(ArtifactProposal.result).where(
                ArtifactProposal.artifact_id.in_(owners),
                ArtifactProposal.target_id == conversation_id,
                ArtifactProposal.result.is_not(None),
                ArtifactProposal.mode.in_(("edit", "restore")),
            )
        )
        saved = {row["version_id"] for row in results if row}
    selected: dict[uuid.UUID, ArtifactVersion] = {}
    for v in await db.scalars(query.order_by(ArtifactVersion.version_number.desc())):
        if v.artifact_id in selected:
            continue
        local = owners[v.artifact_id] == conversation_id
        if pins is not None:
            if not local or pins.get(str(v.artifact_id)) != str(v.id):
                continue
        elif str(v.id) not in saved and (
            not local or (v.metadata_json or {}).get("mode") in ("edit", "restore")
        ):
            continue
        selected[v.artifact_id] = v
    return [
        _summary_from_artifact_with_version(a, selected[a.id])
        for a in artifacts
        if a.id in selected
    ]


async def list_conversation_artifacts_by_message_id(
    db: AsyncSession,
    *,
    context: OrgContext,
    conversation_id: uuid.UUID,
    pins: dict[str, str] | None = None,
    before: datetime | None = None,
) -> dict[str, list[ArtifactSummary]]:
    await require_private_actor(db, context)
    artifacts = (
        (
            await db.execute(
                select(ConversationArtifact)
                .where(
                    await readable_artifact_predicate(
                        db, context, ConversationArtifact.conversation_id == conversation_id
                    ),
                    ConversationArtifact.conversation_id == conversation_id,
                    ConversationArtifact.status != "deleted",
                )
                .order_by(
                    ConversationArtifact.created_at.asc(),
                    ConversationArtifact.display_name.asc(),
                )
            )
        )
        .scalars()
        .all()
    )
    if not artifacts:
        return {}

    turns_without_direct_links = {
        artifact.assistant_msg_id for artifact in artifacts if not artifact.linked_message_ids
    }
    turn_links: dict[str, list[str]] = {}
    if turns_without_direct_links:
        rows = await db.execute(
            select(MessageEvent.assistant_msg_id, MessageEvent.linked_message_ids).where(
                MessageEvent.conversation_id == conversation_id,
                MessageEvent.assistant_msg_id.in_(turns_without_direct_links),
            )
        )
        for assistant_msg_id, linked_message_ids in rows.all():
            if isinstance(linked_message_ids, list):
                turn_links[assistant_msg_id] = [
                    str(message_id) for message_id in linked_message_ids
                ]

    by_message_id: dict[str, list[ArtifactSummary]] = defaultdict(list)
    summaries = await _conversation_cards(
        db, artifacts, conversation_id, pins=pins, original=True, before=before
    )
    summary_by_artifact_id = {summary.id: summary for summary in summaries}

    for artifact in artifacts:
        linked_message_ids = artifact.linked_message_ids or turn_links.get(
            artifact.assistant_msg_id
        )
        if not linked_message_ids:
            continue
        if artifact.id not in summary_by_artifact_id:
            continue
        summary = summary_by_artifact_id[artifact.id]
        for message_id in linked_message_ids:
            by_message_id[str(message_id)].append(summary)
    return by_message_id


async def find_script_file(
    db: AsyncSession, *, context: OrgContext, conversation_id: uuid.UUID, logical_path: str
) -> ArtifactSummary:
    """The file a script of this chat saved under a name, as the answer that made it left it.

    Later edits and copies that the person saved under the same name are other files. The newest
    answer wins, as it does in the output folder.
    """
    named = and_(
        ConversationArtifact.conversation_id == conversation_id,
        ConversationArtifact.logical_path == logical_path,
        ConversationArtifact.source_tool_name == "execute_in_skill",
        ConversationArtifact.status != "deleted",
    )
    artifacts = await db.scalars(
        select(ConversationArtifact)
        .where(named, await readable_artifact_predicate(db, context, named))
        .order_by(ConversationArtifact.created_at.desc(), ConversationArtifact.id.desc())
        .limit(1)
    )
    cards = await _conversation_cards(db, artifacts.all(), conversation_id, original=True)
    if not cards:
        raise ArtifactNotFoundError("artifact not found")
    return cards[0]


async def list_library_artifacts(
    db: AsyncSession,
    *,
    context: OrgContext,
    q: str | None,
    agent_id: uuid.UUID | None,
    conversation_id: uuid.UUID | None,
    kind: str | None,
    favorite: bool | None,
    limit: int,
    cursor: str | None,
) -> ArtifactLibraryPage:
    conversation = None
    if conversation_id is None:
        await require_private_actor(db, context)
    else:
        conversation = await require_private_conversation(db, conversation_id, context)
    limit = max(1, min(limit, 100))
    filters = [ConversationArtifact.status != "deleted"]
    if q:
        titles = (
            select(Conversation.id)
            .where(
                Conversation.title.icontains(q, autoescape=True),
                private_scope_predicate(Conversation, context),
            )
            .correlate(None)
        )
        filters.append(
            or_(
                ConversationArtifact.display_name.icontains(q, autoescape=True),
                ConversationArtifact.logical_path.icontains(q, autoescape=True),
                ConversationArtifact.conversation_id.in_(titles),
            )
        )
    if agent_id is not None:
        filters.append(ConversationArtifact.agent_id == agent_id)
    if conversation_id is not None:
        filters.append(ConversationArtifact.conversation_id == conversation_id)
    if kind:
        filters.append(ConversationArtifact.artifact_kind == kind)
    if favorite is not None:
        filters.append(ConversationArtifact.is_favorite == favorite)
    if cursor:
        decoded_cursor = _decode_library_cursor(cursor)
        if decoded_cursor is not None:
            cursor_dt, cursor_id = decoded_cursor
            if cursor_id is not None:
                filters.append(
                    or_(
                        ConversationArtifact.created_at < cursor_dt,
                        and_(
                            ConversationArtifact.created_at == cursor_dt,
                            ConversationArtifact.id < cursor_id,
                        ),
                    )
                )
            else:
                filters.append(ConversationArtifact.created_at < cursor_dt)

    filters.append(
        await readable_artifact_predicate(db, context, *filters, conversation=conversation)
    )
    rows = (
        (
            await db.execute(
                select(ConversationArtifact)
                .where(*filters)
                .order_by(ConversationArtifact.created_at.desc(), ConversationArtifact.id.desc())
                .limit(limit + 1)
            )
        )
        .scalars()
        .all()
    )
    has_more = len(rows) > limit
    artifacts = rows[:limit]
    items = await _summaries_from_artifacts(db, artifacts, include_names=True)
    next_cursor = _encode_library_cursor(artifacts[-1]) if has_more and artifacts else None
    return ArtifactLibraryPage(items=items, next_cursor=next_cursor, has_more=has_more)


async def list_recent_artifacts(
    db: AsyncSession,
    *,
    context: OrgContext,
    limit: int,
) -> list[ArtifactSummary]:
    await require_private_actor(db, context)
    rows = (
        (
            await db.execute(
                select(ConversationArtifact)
                .where(
                    await readable_artifact_predicate(
                        db, context, ConversationArtifact.status != "deleted"
                    ),
                    ConversationArtifact.status != "deleted",
                )
                .order_by(
                    ConversationArtifact.last_opened_at.desc().nullslast(),
                    ConversationArtifact.created_at.desc(),
                )
                .limit(max(1, min(limit, 50)))
            )
        )
        .scalars()
        .all()
    )
    return await _summaries_from_artifacts(db, rows, include_names=True)


async def set_artifact_favorite(
    db: AsyncSession,
    *,
    context: OrgContext,
    artifact_id: uuid.UUID | str,
    is_favorite: bool,
) -> ArtifactSummary:
    artifact = await _get_owned_artifact(db, context=context, artifact_id=artifact_id)
    artifact.is_favorite = is_favorite
    await db.flush()
    return await _summary_from_artifact(db, artifact, include_names=True)


async def record_artifact_opened(
    db: AsyncSession,
    *,
    context: OrgContext,
    artifact_id: uuid.UUID | str,
) -> ArtifactSummary:
    artifact = await _get_owned_artifact(db, context=context, artifact_id=artifact_id)
    artifact.last_opened_at = datetime.now(UTC).replace(tzinfo=None)
    artifact.preview_count += 1
    await db.flush()
    return await _summary_from_artifact(db, artifact, include_names=True)


async def record_artifact_download(
    db: AsyncSession,
    *,
    context: OrgContext,
    artifact_id: uuid.UUID | str,
) -> ArtifactSummary:
    artifact = await _get_owned_artifact(db, context=context, artifact_id=artifact_id)
    artifact.download_count += 1
    await db.flush()
    return await _summary_from_artifact(db, artifact, include_names=True)


async def get_library_stats(db: AsyncSession, *, context: OrgContext) -> ArtifactLibraryStats:
    await require_private_actor(db, context)
    filters = [ConversationArtifact.status != "deleted"]
    filters.append(await readable_artifact_predicate(db, context, *filters))
    recent_cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=7)

    total_count, total_size, favorite_count, recent_count = (
        await db.execute(
            select(
                func.count(ConversationArtifact.id),
                func.coalesce(func.sum(ConversationArtifact.size_bytes), 0),
                func.coalesce(
                    func.sum(
                        case(
                            (ConversationArtifact.is_favorite.is_(True), 1),
                            else_=0,
                        )
                    ),
                    0,
                ),
                func.coalesce(
                    func.sum(
                        case(
                            (ConversationArtifact.created_at >= recent_cutoff, 1),
                            else_=0,
                        )
                    ),
                    0,
                ),
            ).where(*filters)
        )
    ).one()
    kind_rows = (
        await db.execute(
            select(
                ConversationArtifact.artifact_kind,
                func.count(ConversationArtifact.id),
                func.coalesce(func.sum(ConversationArtifact.size_bytes), 0),
            )
            .where(*filters)
            .group_by(ConversationArtifact.artifact_kind)
            .order_by(ConversationArtifact.artifact_kind.asc())
        )
    ).all()

    return ArtifactLibraryStats(
        total_count=int(total_count or 0),
        total_size_bytes=int(total_size or 0),
        favorite_count=int(favorite_count or 0),
        by_kind=[
            ArtifactKindStat(kind=kind, count=int(count), size_bytes=int(size_bytes or 0))
            for kind, count, size_bytes in kind_rows
        ],
        recent_count_7d=int(recent_count or 0),
    )


async def delete_artifact(
    db: AsyncSession,
    *,
    context: OrgContext,
    artifact_id: uuid.UUID | str,
    conversation_id: uuid.UUID | None = None,
) -> None:
    artifact = await _get_owned_artifact(
        db,
        context=context,
        artifact_id=artifact_id,
        conversation_id=conversation_id,
    )
    artifact.status = "deleted"
    await db.flush()


async def _get_owned_artifact(
    db: AsyncSession,
    *,
    context: OrgContext,
    artifact_id: uuid.UUID | str,
    conversation_id: uuid.UUID | None = None,
) -> ConversationArtifact:
    await resolve_private_actor(
        db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
    )
    artifact_uuid = uuid.UUID(str(artifact_id))
    filters = [
        ConversationArtifact.id == artifact_uuid,
        ConversationArtifact.status != "deleted",
    ]
    if conversation_id is not None:
        filters.append(ConversationArtifact.conversation_id == conversation_id)
    filters.append(await readable_artifact_predicate(db, context, *filters))
    artifact = (await db.execute(select(ConversationArtifact).where(*filters))).scalar_one_or_none()
    if artifact is None:
        raise ArtifactNotFoundError("artifact not found")
    return artifact


async def _get_owned_artifact_with_version(
    db: AsyncSession,
    *,
    context: OrgContext,
    artifact_id: uuid.UUID | str,
    conversation_id: uuid.UUID | None = None,
    version_id: uuid.UUID | None = None,
) -> tuple[ConversationArtifact, ArtifactVersion]:
    artifact = await _get_owned_artifact(
        db,
        context=context,
        artifact_id=artifact_id,
        conversation_id=conversation_id,
    )
    if version_id is None or version_id == artifact.current_version_id:
        return artifact, await _current_version(db, artifact)
    from app.authz.artifact_scope import private_artifact_predicate

    version = await db.scalar(
        select(ArtifactVersion)
        .join(ConversationArtifact, ConversationArtifact.id == ArtifactVersion.artifact_id)
        .where(
            private_artifact_predicate(context),
            ConversationArtifact.status == "ready",
            ArtifactVersion.id == version_id,
            ArtifactVersion.artifact_id == artifact.id,
        )
    )
    if version is None:
        raise ArtifactNotFoundError("artifact version not found")
    return artifact, version
