"""Current room authority over an assignment's journal and its exact physical runs."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.checkpoint_messages import checkpoint_messages, run_checkpoint
from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.room_work_audience import RoomRunDetailAudience, require_room_work_audience
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.room_plan import (
    ROOM_PLAN_TOOL,
    RoomPlanItem,
    plan_args,
    valid_plan_receipt,
)
from app.conversation_gate.stream_text import checked_message_text
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent
from app.models.room_journal import RoomEvent
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.schemas.office_work_record import (
    OfficePlanItem,
    OfficeToolStep,
    OfficeWorkMoment,
    OfficeWorkRecord,
    OfficeWorkRun,
)
from app.services import trace_storage
from app.services.room_timeline_projection import TimelineScope
from app.services.room_timeline_work_scope import assignment_detail_authority, timeline_work_source

_TOOLS = frozenset(
    {"ask_user", "current_datetime", "naver_search_news", "ask_room_agent", "write_todos"}
)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _timestamp(value: object, fallback: datetime) -> datetime:
    if isinstance(value, str):
        try:
            return _utc(datetime.fromisoformat(value))
        except ValueError:
            pass
    return _utc(fallback)


def _calls(data: dict[str, Any]) -> list[dict[str, Any]]:
    calls = data.get("tool_calls")
    return [call for call in calls if isinstance(call, dict)] if isinstance(calls, list) else []


async def _run_record(
    db: AsyncSession, actor: OrgContext, scope: TimelineScope, run: ConversationRun
) -> OfficeWorkRun:
    result = OfficeWorkRun(
        id=run.id,
        status=run.status,
        started_at=_utc(run.started_at or run.created_at),
        plan=[],
        tools=[],
    )
    record = await db.scalar(
        select(MessageEvent).where(
            MessageEvent.conversation_id == run.conversation_id,
            MessageEvent.assistant_msg_id == str(run.id),
        )
    )
    if record is None:
        return result
    calls: dict[tuple[str, str], OfficeToolStep] = {}
    for event in await trace_storage.load_events(db, record):
        if event.get("run_id") != str(run.id) or event.get("namespace") != []:
            continue
        data = event.get("data")
        if not isinstance(data, dict):
            continue
        at = _timestamp(event.get("timestamp"), run.created_at)
        method = event.get("method")
        if (
            method == "messages"
            and data.get("type") in ("ai", "AIMessage")
            and isinstance(message_id := data.get("id"), str)
        ):
            for call in _calls(data):
                name, key = call.get("name"), call.get("id")
                if isinstance(name, str) and name in _TOOLS and isinstance(key, str):
                    calls.setdefault(
                        (message_id, key), OfficeToolStep(name=name, status="running", at=at)
                    )
    result.tools = list(calls.values())
    if not calls:
        return result
    plan = await _committed_plan(db, actor, run, calls)
    for item in plan:
        try:
            safe = await checked_message_text(scope.policy, item.content, direction="egress")
        except GateRejected:
            continue
        if safe.strip():
            result.plan.append(OfficePlanItem(content=safe, status=item.status))
    return result


async def _committed_plan(
    db: AsyncSession,
    actor: OrgContext,
    run: ConversationRun,
    calls: dict[tuple[str, str], OfficeToolStep],
) -> list[RoomPlanItem]:
    saver = await conversation_checkpointer(str(run.conversation_id), actor, db=db)
    head = await run_checkpoint(run.conversation_id, run.id, saver=saver, tenant_id=actor.tenant_id)
    if head is None:
        return []
    plan: list[RoomPlanItem] = []
    pending: dict[str, tuple[OfficeToolStep, object]] = {}
    for message in await checkpoint_messages(saver, head):
        if isinstance(message, AIMessage) and message.id is not None:
            for call in message.tool_calls:
                key = call.get("id")
                if isinstance(key, str) and (step := calls.get((message.id, key))):
                    pending[key] = (step, call.get("args"))
        elif isinstance(message, ToolMessage) and (seen := pending.pop(message.tool_call_id, None)):
            step, args = seen
            if message.name != step.name:
                continue
            step.status = "failed" if message.status == "error" else "completed"
            if step.name == ROOM_PLAN_TOOL and step.status == "completed":
                try:
                    items = plan_args(args)
                except GateRejected:
                    continue
                if valid_plan_receipt(message.content, items):
                    plan = items
    return plan


async def _moments(
    db: AsyncSession, attempt: RoomAssignment, recipient: UUID | None = None
) -> list[OfficeWorkMoment]:
    e = RoomEvent
    rows = await db.execute(
        select(e.status, e.created_at)
        .where(
            e.tenant_id == attempt.tenant_id,
            e.org_id == attempt.org_id,
            e.room_id == attempt.room_id,
            e.assignment_id == attempt.id,
            e.request_id == attempt.request_id,
            e.attempt_no == attempt.attempt_no,
            e.origin_kind == "assignment",
            e.origin_id == attempt.id,
            e.kind == "assignment.status",
            e.audience == ("room" if recipient is None else "requester"),
            e.recipient_user_id == recipient,
        )
        .order_by(e.seq.desc())
        .limit(100)
    )
    moments: list[OfficeWorkMoment] = []
    for status, at in reversed(rows.all()):
        if status and (not moments or moments[-1].state != status):
            moments.append(OfficeWorkMoment(state=status, at=_utc(at)))
    return moments


async def read_office_work_record(
    db: AsyncSession,
    actor: OrgContext,
    scope: TimelineScope,
    assignment_id: UUID,
    attempt_no: int,
) -> OfficeWorkRecord:
    source = await timeline_work_source(
        db, actor, scope.room_id, assignment_id, scope.authz, scope.policy
    )
    attempt = source.attempt
    if attempt.attempt_no != attempt_no or source.period_id != scope.period_id:
        raise room_not_found()
    work = OfficeWorkRecord(
        assignment_id=assignment_id,
        attempt_no=attempt_no,
        moments=await _moments(db, attempt),
        runs=[],
    )
    try:
        await assignment_detail_authority(
            db, actor, attempt, source.request, source.period_id, scope.authz
        )
    except AppError as error:
        if error.status in (403, 404):
            return work
        raise
    if not work.moments:
        # Peer assignments have no room-wide status. Recheck this audience
        # at delivery even if the first run hasn't started yet.
        work.set_requester_moments(await _moments(db, attempt, actor.user_id))
    links = RoomAssignmentRun
    runs = await db.scalars(
        select(ConversationRun)
        .join(links, links.run_id == ConversationRun.id)
        .where(
            links.assignment_id == assignment_id,
            links.request_id == source.request.id,
            links.room_id == scope.room_id,
            links.org_id == actor.org_id,
            links.tenant_id == actor.tenant_id,
        )
        .order_by(links.created_at.desc(), links.run_id.desc())
        .limit(20)
    )
    for run in runs:
        try:
            await require_room_work_audience(
                db,
                actor,
                scope.room_id,
                RoomRunDetailAudience(source.request.id, assignment_id, run.id),
                authz=scope.authz,
            )
        except AppError as error:
            if error.status in (403, 404):
                continue
            raise
        work.runs.append(await _run_record(db, actor, scope, run))
    return work


async def verify_office_record_audience(
    db: AsyncSession, actor: OrgContext, scope: TimelineScope, record: OfficeWorkRecord
) -> None:
    source = await timeline_work_source(db, actor, scope.room_id, record.assignment_id, scope.authz)
    if source.period_id != scope.period_id or source.attempt.attempt_no != record.attempt_no:
        raise room_not_found()
    if record.requires_detail:
        await assignment_detail_authority(
            db, actor, source.attempt, source.request, source.period_id, scope.authz
        )
