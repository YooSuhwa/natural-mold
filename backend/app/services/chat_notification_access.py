"""Resolve stored chat transitions against today's recipient, run and result version."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from uuid import UUID

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.authz import denials
from app.authz.artifact_scope import (
    artifact_authored_by_run,
    private_artifact_predicate,
    readable_artifact_predicate,
)
from app.authz.notification_delivery_scope import lock_active_notice_recipient
from app.authz.notifications import RETENTION, now
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.scoping import private_scope_predicate, same_private_scope
from app.exceptions import AppError
from app.models.chat_notification_outbox import ChatNotificationOutbox
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.models.conversation_goal import ConversationGoal, GoalTransitionIntent
from app.models.conversation_run import ConversationRun
from app.models.independent_chat_job import IndependentChatJob
from app.models.notification import Notification
from app.schemas.notification import ChatNotificationDestination
from app.services.artifacts.errors import ArtifactNotFoundError

WORK_TARGET = "chat_work_transition"


def personal_work_notice_scope() -> ColumnElement[bool]:
    """Count a work receipt only while its origin belongs to the personal bell."""
    ref = ChatNotificationOutbox
    parent = aliased(Conversation)
    job = IndependentChatJob
    personal_parent = (
        select(job.id)
        .join(parent, parent.id == job.parent_conversation_id)
        .where(
            job.id == ref.source_id,
            job.child_conversation_id == ref.conversation_id,
            same_private_scope(job, ref),
            same_private_scope(parent, ref),
            parent.source != ROOM_SOURCE,
        )
        .correlate(ref)
        .exists()
    )
    personal_receipt = (
        select(ref.id)
        .select_from(ref)
        .join(Conversation, Conversation.id == ref.conversation_id)
        .join(ConversationRun, ConversationRun.id == ref.run_id)
        .where(
            ref.id == Notification.target_id,
            ref.notification_id == Notification.id,
            ref.kind == Notification.kind,
            same_private_scope(Notification, ref),
            same_private_scope(Conversation, ref),
            ConversationRun.conversation_id == ref.conversation_id,
            same_private_scope(ConversationRun, ref),
            Conversation.source != ROOM_SOURCE,
            or_(ref.kind != "chat_task.completed", personal_parent),
        )
        .correlate(Notification)
        .exists()
    )
    return or_(Notification.target_type.is_distinct_from(WORK_TARGET), personal_receipt)


def _references_checked_version(
    payload: Mapping[str, object],
    artifact_id: UUID | None,
    version_id: UUID | None,
    sha256: str | None,
) -> bool:
    evidence = payload.get("evidence")
    if not isinstance(evidence, dict) or evidence.get("all_passed") is not True:
        return False
    checks = evidence.get("checks")
    if not isinstance(checks, list) or not all(
        isinstance(check, dict) and check.get("passed") is True for check in checks
    ):
        return False
    return any(
        artifact_id is not None
        and check.get("artifact_id") == str(artifact_id)
        and check.get("version_id") == str(version_id)
        and check.get("sha256") == sha256
        for check in checks
    )


async def _authorized_destinations(
    db: AsyncSession, ctx: OrgContext, ids: Collection[UUID], *, published: bool
) -> dict[UUID, ChatNotificationDestination]:
    if not ids:
        return {}
    try:
        await require_private_actor(db, ctx)
    except AppError as exc:
        if exc.status not in {403, 404, 409}:
            raise
        return {}

    ref = ChatNotificationOutbox
    goal = ConversationGoal
    intent = GoalTransitionIntent
    version = ArtifactVersion
    artifact = ConversationArtifact
    query = (
        select(
            ref, Conversation.agent_id, version.original_filename, version.sha256, intent.payload
        )
        .join(Conversation, Conversation.id == ref.conversation_id)
        .join(ConversationRun, ConversationRun.id == ref.run_id)
        .outerjoin(goal, goal.id == ref.goal_id)
        .outerjoin(intent, intent.id == ref.source_id)
        .outerjoin(artifact, artifact.id == ref.artifact_id)
        .outerjoin(version, version.id == ref.version_id)
        .where(
            ref.id.in_(ids),
            private_scope_predicate(ref, ctx),
            same_private_scope(Conversation, ref),
            Conversation.source != ROOM_SOURCE,
            ConversationRun.conversation_id == ref.conversation_id,
            same_private_scope(ConversationRun, ref),
            or_(
                and_(ref.artifact_id.is_(None), ref.version_id.is_(None)),
                and_(
                    artifact.conversation_id == ref.conversation_id,
                    same_private_scope(artifact, ref),
                    artifact.status == "ready",
                    version.artifact_id == artifact.id,
                ),
            ),
            or_(
                and_(
                    goal.conversation_id == ref.conversation_id,
                    same_private_scope(goal, ref),
                    goal.version == ref.goal_version,
                    goal.revision == ref.goal_revision,
                    intent.goal_id == ref.goal_id,
                    intent.goal_version == ref.goal_version,
                    intent.goal_revision == ref.goal_revision,
                    intent.run_id == ref.run_id,
                    intent.kind == goal.status,
                    or_(
                        and_(ref.kind == "chat_goal.completed", goal.status == "completed"),
                        and_(ref.kind == "chat_goal.blocked", goal.status == "blocked"),
                    ),
                ),
                and_(
                    ref.kind == "chat_task.completed",
                    Conversation.source == "independent_job",
                    ConversationRun.status == "completed",
                    or_(
                        ref.artifact_id.is_(None),
                        and_(
                            artifact.agent_id == ConversationRun.agent_id,
                            artifact_authored_by_run(ConversationRun.id),
                        ),
                    ),
                ),
            ),
        )
    )
    if published:
        query = query.join(Notification, Notification.id == ref.notification_id).where(
            same_private_scope(Notification, ref),
            Notification.target_type == WORK_TARGET,
            Notification.target_id == ref.id,
            Notification.kind == ref.kind,
            Notification.created_at >= now() - RETENTION,
        )
    rows = (await db.execute(query)).tuples().all()
    job_refs = {
        row.source_id: (row.conversation_id, row.run_id)
        for row, *_ in rows
        if row.kind == "chat_task.completed"
    }
    visible_jobs: set[UUID] = set()
    if job_refs:
        from app.services.independent_job_runs import notification_jobs_visible

        visible_jobs = await notification_jobs_visible(
            db, job_refs, ctx, propagate_outage=not published
        )

    found = {}
    for row, agent, filename, digest, payload in rows:
        if row.kind == "chat_task.completed" and row.source_id not in visible_jobs:
            continue
        if row.kind == "chat_goal.completed" and not _references_checked_version(
            payload or {}, row.artifact_id, row.version_id, digest
        ):
            continue
        found[row.id] = ChatNotificationDestination(
            conversation_id=row.conversation_id,
            agent_id=agent,
            run_id=row.run_id,
            goal_id=row.goal_id,
            job_id=row.source_id if row.kind == "chat_task.completed" else None,
            artifact_id=row.artifact_id,
            version_id=row.version_id,
            filename=filename,
        )
    return found


async def resolve_work_destination(
    db: AsyncSession, ref: ChatNotificationOutbox
) -> ChatNotificationDestination | None:
    ctx = OrgContext(org_id=ref.org_id, tenant_id=ref.tenant_id, user_id=ref.user_id)
    if ref.goal_id is not None:
        if not await lock_active_notice_recipient(db, ctx):
            return None
        conversation = await db.scalar(
            select(Conversation.id)
            .where(
                Conversation.id == ref.conversation_id,
                private_scope_predicate(Conversation, ctx),
                Conversation.source != ROOM_SOURCE,
            )
            .with_for_update(read=True, nowait=True)
        )
        if conversation is None:
            return None
        goal = await db.scalar(
            select(ConversationGoal.id)
            .where(
                ConversationGoal.id == ref.goal_id,
                ConversationGoal.conversation_id == ref.conversation_id,
                ConversationGoal.version == ref.goal_version,
                ConversationGoal.revision == ref.goal_revision,
                private_scope_predicate(ConversationGoal, ctx),
            )
            .with_for_update(read=True, nowait=True)
        )
        if goal is None:
            return None
    destinations = await _authorized_destinations(db, ctx, [ref.id], published=False)
    destination = destinations.get(ref.id)
    if destination is not None and ref.kind == "chat_task.completed":
        from app.services.independent_notification_delivery import lock_job_delivery

        if not await lock_job_delivery(
            db, ctx, job_id=ref.source_id, conversation_id=ref.conversation_id, run_id=ref.run_id
        ):
            return None
    return destination


async def accessible_work_targets(
    db: AsyncSession,
    ctx: OrgContext,
    ids: Collection[UUID],
    *,
    labels: dict[UUID, str] | None = None,
) -> set[str]:
    from app.conversation_gate.metadata import VisibleTitles

    found = await _authorized_destinations(db, ctx, ids, published=True)
    if labels is not None and found:
        titles = await VisibleTitles.for_list(db, ctx)
        rows = await db.execute(
            select(Conversation.id, Conversation.title, Conversation.agent_name_snapshot).where(
                Conversation.id.in_({dest.conversation_id for dest in found.values()}),
                private_scope_predicate(Conversation, ctx),
                Conversation.source != ROOM_SOURCE,
            )
        )
        current = {}
        for cid, title, agent in rows:
            current[cid] = " · ".join(
                part for part in (await titles.title(title), await titles.title(agent)) if part
            )
        await titles.confirm(db, ctx)
        labels.update(
            {
                key: current[dest.conversation_id]
                for key, dest in found.items()
                if current.get(dest.conversation_id)
            }
        )
    return {f"{WORK_TARGET}:{key}" for key in found}


async def open_chat_notification(
    db: AsyncSession, ctx: OrgContext, notification_id: UUID
) -> ChatNotificationDestination:
    target = await db.scalar(
        select(Notification.target_id)
        .join(ChatNotificationOutbox, ChatNotificationOutbox.notification_id == Notification.id)
        .where(
            ChatNotificationOutbox.id == Notification.target_id,
            Notification.id == notification_id,
            private_scope_predicate(Notification, ctx),
            Notification.target_type == WORK_TARGET,
        )
    )
    if target is not None:
        found = await _authorized_destinations(db, ctx, [target], published=True)
        if target in found:
            return found[target]
    raise denials.not_found()


async def get_chat_notification_result(
    db: AsyncSession, ctx: OrgContext, notification_id: UUID
) -> tuple[bytes, str]:
    from app.services.conversation_goal_evidence import read_verified_artifact_version

    destination = await open_chat_notification(db, ctx, notification_id)
    if destination.version_id is None or destination.artifact_id is None:
        raise denials.not_found()
    scope = private_artifact_predicate(ctx)
    if destination.job_id is not None:
        turn = ConversationArtifact.assistant_msg_id == str(destination.run_id)
        readable = await readable_artifact_predicate(
            db,
            ctx,
            ConversationArtifact.id == destination.artifact_id,
            ConversationArtifact.conversation_id == destination.conversation_id,
            turn,
        )
        scope = and_(readable, turn, ConversationArtifact.agent_id == destination.agent_id)
    try:
        version, content = await read_verified_artifact_version(
            db,
            context=ctx,
            conversation_id=destination.conversation_id,
            artifact_id=destination.artifact_id,
            version_id=destination.version_id,
            scope=scope,
        )
    except ArtifactNotFoundError as exc:
        raise denials.not_found() from exc
    return content, version.original_filename
