"""Resolve only the authorized, immutable output referenced by a Room journal event."""

from collections.abc import AsyncGenerator
from dataclasses import dataclass, field, replace
from typing import Literal
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.room_work_audience import (
    RoomAssignmentSummaryAudience,
    RoomRunDetailAudience,
    require_room_work_audience,
)
from app.authz.service import AuthzService
from app.conversation_gate.policy import read_room_publication_policy
from app.conversation_gate.stream_text import checked_message_text
from app.exceptions import AppError
from app.models.room_journal import RoomCommandReceipt, RoomEvent
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.services.room_file_materials import result_file_format_for_row
from app.services.room_result_grade import current_room_result_is_public, latest_room_result_run


@dataclass(frozen=True, slots=True)
class RoomResultView:
    id: UUID
    version: int
    assignment_id: UUID
    request_id: UUID
    thread_id: UUID
    agent_id: UUID
    room_agent_id: UUID
    body: str = field(repr=False)
    audience: Literal["room", "requester"]
    status: Literal["published", "preview"]
    can_publish: bool


def _scope(
    actor: OrgContext, room_id: UUID
) -> Select[tuple[RoomAssignmentResult, RoomAssignment, RoomRequest, UUID]]:
    r, a, q, m = RoomAssignmentResult, RoomAssignment, RoomRequest, RoomMessage
    return (
        select(r, a, q, m.thread_id)
        .join(a, a.id == r.assignment_id)
        .join(q, q.id == a.request_id)
        .join(m, m.id == q.message_id)
        .where(
            r.request_id == q.id,
            *(table.tenant_id == actor.tenant_id for table in (r, a, q, m)),
            *(table.org_id == actor.org_id for table in (r, a, q, m)),
            *(table.room_id == room_id for table in (r, a, q, m)),
        )
        .options(defer(r.body), defer(r.approved_body))
        .execution_options(populate_existing=True)
    )


async def authorize_result_preview_source(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    assignment_id: UUID,
    result_id: UUID,
    *,
    authz: AuthzService | None = None,
) -> tuple[RoomAssignmentResult, RoomAssignment, RoomRequest, UUID]:
    r = RoomAssignmentResult
    record = (
        (
            await db.execute(
                _scope(actor, room_id).where(
                    r.id == result_id,
                    r.assignment_id == assignment_id,
                    RoomRequest.requester_user_id == actor.user_id,
                )
            )
        )
        .tuples()
        .one_or_none()
    )
    if record is None:
        raise room_not_found()
    result, assignment, request, thread_id = record
    grant = await require_room_work_audience(
        db,
        actor,
        room_id,
        RoomRunDetailAudience(request.id, assignment.id, result.run_id),
        authz=authz,
    )
    if grant.member_period_id != request.member_period_id:
        raise room_not_found()
    return result, assignment, request, thread_id


async def authorize_result_preview(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    assignment_id: UUID,
    result_id: UUID,
    *,
    authz: AuthzService | None = None,
) -> tuple[RoomAssignmentResult, RoomAssignment, RoomRequest, UUID]:
    from app.services.room_timeline_assignments import authorize_assignment_detail

    source = await authorize_result_preview_source(
        db, actor, room_id, assignment_id, result_id, authz=authz
    )
    await authorize_assignment_detail(db, actor, room_id, assignment_id, authz or current_authz())
    await db.refresh(source[0], attribute_names=["body"])
    return source


async def result_publishable(
    db: AsyncSession, result: RoomAssignmentResult, assignment: RoomAssignment
) -> bool:
    return (
        not result.was_room_safe
        and result.approved_receipt_id is None
        and assignment.is_current
        and assignment.status == "completed"
        and assignment.hold_reason is None
        and await latest_room_result_run(db, assignment, result.run_id)
        and await result_file_format_for_row(db, assignment=assignment) is None
    )


async def can_publish_assignment_result(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    assignment_id: UUID,
    authz: AuthzService | None = None,
    through_seq: int | None = None,
) -> bool:
    eligible = publishable_result_ids(
        db,
        actor,
        room_id=room_id,
        assignment_id=assignment_id,
        authz=authz,
        through_seq=through_seq,
    )
    try:
        return await anext(eligible, None) is not None
    finally:
        await eligible.aclose()


async def publishable_result_ids(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    assignment_id: UUID,
    authz: AuthzService | None = None,
    through_seq: int | None = None,
) -> AsyncGenerator[UUID, None]:
    r = RoomAssignmentResult
    statement = select(r.id).where(
        r.room_id == room_id,
        r.tenant_id == actor.tenant_id,
        r.org_id == actor.org_id,
        r.assignment_id == assignment_id,
        r.was_room_safe.is_(False),
        r.approved_receipt_id.is_(None),
    )
    if through_seq is not None:
        # A late preview has its own requester status. Do not grant its control
        # on an older in-flight completion. Always recheck current access below.
        e = RoomEvent
        statement = statement.where(
            select(e.id)
            .where(
                e.tenant_id == r.tenant_id,
                e.org_id == r.org_id,
                e.room_id == r.room_id,
                e.assignment_id == r.assignment_id,
                e.origin_kind == "run",
                e.origin_id == r.run_id,
                e.kind == "result.published",
                e.audience == "requester",
                e.recipient_user_id == actor.user_id,
                e.seq <= through_seq,
            )
            .exists()
        )
    result_ids = await db.scalars(statement.order_by(r.created_at.desc(), r.id))
    for result_id in result_ids:
        try:
            result, assignment, _, _ = await authorize_result_preview(
                db,
                actor,
                room_id,
                assignment_id,
                result_id,
                authz=authz,
            )
            if await result_publishable(db, result, assignment):
                policy = await read_room_publication_policy(db, actor.tenant_id)
                if (await checked_message_text(policy, result.body, direction="egress")).strip():
                    yield result_id
        except AppError as error:
            if error.status not in {403, 404, 422}:
                raise


async def _load_result_source(
    db: AsyncSession, actor: OrgContext, event: RoomEvent, *, authz: AuthzService | None = None
) -> RoomResultView | None:
    if (
        event.kind != "result.published"
        or (event.tenant_id, event.org_id) != (actor.tenant_id, actor.org_id)
        or event.assignment_id is None
        or event.request_id is None
        or event.audience == "requester"
        and event.recipient_user_id != actor.user_id
    ):
        return None
    r = RoomAssignmentResult
    query = _scope(actor, event.room_id).where(
        r.assignment_id == event.assignment_id,
        r.request_id == event.request_id,
        r.version == event.object_version,
    )
    if event.origin_kind == "run":
        query = query.where(
            r.run_id == event.origin_id, r.ordinal == event.ordinal, r.frame == event.frame
        )
    elif event.origin_kind == "publication" and event.ordinal == 0 and event.frame == 0:
        receipt = RoomCommandReceipt
        query = query.join(receipt, r.approved_receipt_id == receipt.id).where(
            receipt.id == event.origin_id,
            receipt.operation == "room_publish",
            receipt.room_id == event.room_id,
            receipt.tenant_id == actor.tenant_id,
            receipt.org_id == actor.org_id,
            receipt.actor_user_id == RoomRequest.requester_user_id,
            receipt.member_period_id == RoomRequest.member_period_id,
            receipt.result.is_not(None),
            r.approved_policy_version == event.policy_version,
        )
    else:
        return None
    record = (await db.execute(query)).tuples().one_or_none()
    if record is None:
        return None
    result, assignment, request, thread_id = record
    if event.origin_kind == "publication":
        released = await db.get(RoomCommandReceipt, event.origin_id)
        if released is None or released.result != {
            "resultId": str(result.id),
            "requestId": str(request.id),
            "assignmentId": str(assignment.id),
            "threadId": str(thread_id),
        }:
            return None
    if event.origin_kind == "run" and result.policy_version != event.policy_version:
        return None
    try:
        if event.audience == "requester":
            if (
                event.recipient_user_id != actor.user_id
                or request.requester_user_id != actor.user_id
                or event.origin_kind != "run"
                or result.was_room_safe
                or result.approved_receipt_id is not None
            ):
                return None
            await authorize_result_preview(
                db, actor, event.room_id, assignment.id, result.id, authz=authz
            )
            body = result.body
        elif event.audience == "room" and event.recipient_user_id is None:
            if event.origin_kind == "run":
                physical = await db.scalar(
                    select(RoomAssignmentRun).where(RoomAssignmentRun.run_id == result.run_id)
                )
                if (
                    not result.was_room_safe
                    or physical is None
                    or not await current_room_result_is_public(
                        db,
                        assignment=assignment,
                        physical=physical,
                    )
                ):
                    return None
            await require_room_work_audience(
                db,
                actor,
                event.room_id,
                RoomAssignmentSummaryAudience(request.id, assignment.id),
                authz=authz,
            )
            field_name = "approved_body" if event.origin_kind == "publication" else "body"
            await db.refresh(result, attribute_names=[field_name])
            body = result.approved_body if event.origin_kind == "publication" else result.body
        else:
            return None
        if not body:
            return None
    except AppError as error:
        if error.status in {403, 404, 422}:
            return None
        raise
    if not body.strip():
        return None
    published = result.was_room_safe or result.approved_receipt_id is not None
    return RoomResultView(
        result.id,
        result.version,
        assignment.id,
        request.id,
        thread_id,
        assignment.agent_id,
        assignment.room_agent_id,
        body,
        event.audience,
        "published" if published else "preview",
        event.audience == "requester" and await result_publishable(db, result, assignment),
    )


async def _project_result_source(
    db: AsyncSession,
    actor: OrgContext,
    source: RoomResultView | None,
) -> RoomResultView | None:
    if source is None:
        return None
    try:
        policy = await read_room_publication_policy(db, actor.tenant_id)
        safe = await checked_message_text(policy, source.body, direction="egress")
    except AppError as error:
        if error.status in {403, 404, 422}:
            return None
        raise
    return replace(source, body=safe) if safe.strip() else None


async def read_room_result_event(
    db: AsyncSession,
    actor: OrgContext,
    event: RoomEvent,
    *,
    authz: AuthzService | None = None,
) -> RoomResultView | None:
    source = await _load_result_source(db, actor, event, authz=authz)
    return await _project_result_source(db, actor, source)


async def load_public_result_reply_source(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    result_id: UUID,
    *,
    authz: AuthzService | None = None,
) -> RoomResultView | None:
    r, e = RoomAssignmentResult, RoomEvent
    event = await db.scalar(
        select(e)
        .join(r, r.assignment_id == e.assignment_id)
        .where(
            r.id == result_id,
            r.room_id == room_id,
            e.room_id == room_id,
            r.request_id == e.request_id,
            r.tenant_id == actor.tenant_id,
            r.org_id == actor.org_id,
            e.kind == "result.published",
            e.audience == "room",
            ((e.origin_kind == "run") & (e.origin_id == r.run_id) & r.was_room_safe)
            | ((e.origin_kind == "publication") & (e.origin_id == r.approved_receipt_id)),
        )
    )
    source = await _load_result_source(db, actor, event, authz=authz) if event else None
    if source is None or source.id != result_id:
        return None
    return source


async def resolve_public_result_reply(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    result_id: UUID,
    *,
    authz: AuthzService | None = None,
) -> RoomResultView | None:
    source = await load_public_result_reply_source(db, actor, room_id, result_id, authz=authz)
    return await _project_result_source(db, actor, source)
