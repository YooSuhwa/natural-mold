"""Read only bounded detection counts. A review belongs to the owner of a real user input."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import String, cast, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import gate_feedback_scope
from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.feature_settings import CHAT_GATE_REVIEW, effective_setting
from app.models.audit_event import AuditEvent
from app.models.conversation_run_input import ConversationRunInput
from app.models.gate_feedback import GateFeedback
from app.models.organization import Tenant
from app.schemas.conversation_gate import (
    SETTINGS_KEY,
    GateFeedbackRequest,
    GateObservationDay,
    GateObservationSummary,
    GateReviewItem,
    GateReviewItems,
)
from app.services.audit_service import admission_audit_metadata, record_event
from app.services.tenants.versioning import bump_timestamp, require_current_version, utc_timestamp

DAYS = 14
MIN_REVIEWS = 200
MAX_INCORRECT_PERCENT = 2
PENDING = "conversation_gate_review_pending"
USER_MESSAGE = "conversation.message_send"
FEEDBACK = "conversation.gate_feedback"
INPUT = "conversation_gate.input_observation"
OUTPUT = "conversation_gate.output_observation"


def review_required(company: Tenant) -> bool:
    values = company.settings or {}
    current = values.get(SETTINGS_KEY)
    return values.get(PENDING) is True or (
        isinstance(current, Mapping)
        and current.get("web_mode") == "observe"
        and current.get("display_restriction") == "none"
    )


def _start() -> datetime:
    return (datetime.now(UTC) - timedelta(days=DAYS)).replace(tzinfo=None)


def _detections(metadata: dict[str, Any] | None) -> dict[str, int]:
    valid = admission_audit_metadata(metadata or {})
    return valid.get("observed_counts") or {}


def _own_messages(context: OrgContext, conversation_id: UUID):
    return (
        select(
            AuditEvent.id, ConversationRunInput.id, AuditEvent.event_metadata, AuditEvent.created_at
        )
        .join(ConversationRunInput, ConversationRunInput.id == AuditEvent.id)
        .where(
            gate_feedback_scope.own_input(context, conversation_id),
            AuditEvent.action == USER_MESSAGE,
            AuditEvent.outcome == "success",
            AuditEvent.created_at >= _start(),
        )
    )


def _reviews(context: OrgContext):
    """Read the vote and its last audited change in the same statement, including legacy votes."""
    revisions = (
        select(AuditEvent.target_id, func.max(AuditEvent.created_at).label("updated_at"))
        .where(
            gate_feedback_scope.own_event(context),
            AuditEvent.action == FEEDBACK,
            AuditEvent.target_type == "gate_feedback",
            AuditEvent.outcome == "success",
        )
        .group_by(AuditEvent.target_id)
        .subquery()
    )
    return (
        select(
            GateFeedback.audit_event_id,
            GateFeedback.entity,
            GateFeedback.correct,
            GateFeedback.created_at,
            revisions.c.updated_at,
        )
        .outerjoin(
            revisions,
            func.replace(revisions.c.target_id, "-", "")
            == func.replace(cast(GateFeedback.id, String), "-", ""),
        )
        .where(gate_feedback_scope.own_feedback(context))
    )


async def review_items(
    db: AsyncSession, context: OrgContext, conversation_id: UUID
) -> GateReviewItems:
    if (await effective_setting(db, CHAT_GATE_REVIEW, context)).value is not True:
        return GateReviewItems(items=[])
    messages = _own_messages(context, conversation_id).order_by(AuditEvent.created_at.desc())
    prior = await db.execute(
        _reviews(context).where(
            GateFeedback.audit_event_id.in_(
                messages.with_only_columns(AuditEvent.id).order_by(None)
            ),
        )
    )
    decisions = {(row.audit_event_id, row.entity): row for row in prior}
    items = []
    for event_id, message_id, metadata, created in await db.execute(messages):
        for entity, count in _detections(metadata).items():
            vote = decisions.get((event_id, entity))
            stamp = (vote.updated_at or vote.created_at) if vote else created
            items.append(
                GateReviewItem(
                    audit_event_id=event_id,
                    message_id=message_id,
                    entity=entity,
                    count=count,
                    correct=vote.correct if vote else None,
                    updated_at=utc_timestamp(stamp),
                )
            )
    return GateReviewItems(items=items)


async def submit_feedback(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    data: GateFeedbackRequest,
    if_match: str | None,
) -> datetime:
    def missing() -> AppError:
        return AppError("not_found", "검토할 메시지를 찾을 수 없습니다.", 404)

    if (await effective_setting(db, CHAT_GATE_REVIEW, context)).value is not True:
        raise missing()
    item = (
        await db.execute(
            _own_messages(context, conversation_id)
            .where(AuditEvent.id == data.audit_event_id)
            .with_for_update(of=ConversationRunInput)
        )
    ).one_or_none()
    if item is None or data.entity not in _detections(item.event_metadata):
        raise missing()
    previous = (
        await db.execute(
            _reviews(context).where(
                GateFeedback.audit_event_id == data.audit_event_id,
                GateFeedback.entity == data.entity,
            )
        )
    ).one_or_none()
    current = (previous.updated_at or previous.created_at) if previous else item.created_at
    require_current_version(current, if_match)
    version = bump_timestamp(current)
    feedback_id = (
        await db.execute(
            insert(GateFeedback)
            .values(tenant_id=context.tenant_id, user_id=context.user_id, **data.model_dump())
            .on_conflict_do_update(
                index_elements=[
                    GateFeedback.audit_event_id,
                    GateFeedback.entity,
                    GateFeedback.user_id,
                ],
                set_={"correct": data.correct},
                where=GateFeedback.tenant_id == context.tenant_id,
            )
            .returning(GateFeedback.id)
        )
    ).scalar_one_or_none()
    if feedback_id is None:
        raise missing()
    change = await record_event(
        db,
        tenant_id=context.tenant_id,
        org_id=context.org_id,
        actor_type="user",
        actor_user_id=context.user_id,
        owner_user_id=context.user_id,
        target_owner_user_id=context.user_id,
        action=FEEDBACK,
        target_type="gate_feedback",
        target_id=feedback_id,
        outcome="success",
        metadata={"operation": "update" if previous else "create"},
    )
    change.created_at = version.replace(tzinfo=None)
    await db.commit()
    return version


async def company_summary(db: AsyncSession, tenant_id: UUID) -> GateObservationSummary:
    return await summary(db, await db.get_one(Tenant, tenant_id))


async def summary(db: AsyncSession, tenant: Tenant) -> GateObservationSummary:
    cutoff = _start()
    rows: dict[tuple[date, str], GateObservationDay] = {}
    events = await db.stream(
        select(AuditEvent.created_at, AuditEvent.action, AuditEvent.event_metadata)
        .where(
            AuditEvent.tenant_id == tenant.id,
            AuditEvent.action.in_((USER_MESSAGE, INPUT, OUTPUT)),
            AuditEvent.outcome == "success",
            AuditEvent.created_at >= cutoff,
        )
        .execution_options(yield_per=500)
    )
    async for stamp, action, metadata in events:
        day = stamp.date()
        for entity, count in _detections(metadata).items():
            row = rows.setdefault((day, entity), GateObservationDay(date=day, entity=entity))
            if action == OUTPUT:
                row.outputs += count
            else:
                row.inputs += count
    votes = await db.execute(
        select(
            func.date(AuditEvent.created_at),
            GateFeedback.entity,
            GateFeedback.correct,
            func.count(),
        )
        .select_from(GateFeedback)
        .join(AuditEvent, AuditEvent.id == GateFeedback.audit_event_id)
        .where(
            gate_feedback_scope.feedback_on_own_input(tenant.id),
            AuditEvent.action == USER_MESSAGE,
            AuditEvent.outcome == "success",
            AuditEvent.created_at >= cutoff,
            GateFeedback.created_at >= cutoff.replace(tzinfo=UTC),
        )
        .group_by(func.date(AuditEvent.created_at), GateFeedback.entity, GateFeedback.correct)
    )
    total = incorrect = 0
    for stamp, entity, correct, count in votes:
        day = date.fromisoformat(stamp) if isinstance(stamp, str) else stamp
        record = rows.get((day, entity))
        if record is None:
            continue
        record.confirmed_count += count
        total += count
        if not correct:
            record.incorrect_count += count
            incorrect += count
        record.false_positive_rate = record.incorrect_count / record.confirmed_count
    return GateObservationSummary(
        days=DAYS,
        items=[rows[key] for key in sorted(rows, reverse=True)],
        confirmed_count=total,
        incorrect_count=incorrect,
        false_positive_rate=incorrect / total if total else None,
        can_enforce=total >= MIN_REVIEWS and incorrect * 100 <= total * MAX_INCORRECT_PERCENT,
        review_required=review_required(tenant),
    )
