"""Shared admission limits for all assignees and physical attempts under a room request.

Slot acquisition and run binding use the same room → request locks as dispatch. Run
history is the consumption ledger; releasing a slot never refunds an earlier attempt.
Money is accounted after measurement. A strict policy holds an unquoted paid call.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import feature_settings as features
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command, room_command_held
from app.authz.room_peer_sender import ROOM_HANDOFF, ROOM_PEER_QUESTION
from app.authz.room_work_provenance_scope import claimed_room_input_source
from app.config import settings
from app.conversation_runs.room_controls import ROOM_CONTROL_METADATA_KEY, ROOM_CONTROL_VERSION
from app.exceptions import RoomBudgetExceeded
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.agent import Agent
from app.models.conversation_run import RUN_ACTIVE_STATUSES, ConversationRun
from app.models.model import Model
from app.models.room import Room
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.models.token_usage import TokenUsage
from app.services.room_usage import room_spend

# These conditions may clear when another run settles or the room's active policy changes.
DISPATCH_WAIT_BUDGET_REASONS = frozenset(
    {
        "concurrent_runs",
        "room_spend",
        "unmeasured_spend",
        "unquoted_model",
        "auto_streak",
        "auto_spend",
    }
)


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def _budget_rows(
    db: AsyncSession, room_id: UUID, request_id: UUID, *, lock: bool
) -> tuple[Room, RoomRequest, features.Stored]:
    request_query = select(RoomRequest).where(
        RoomRequest.id == request_id, RoomRequest.room_id == room_id
    )
    request = await db.scalar(request_query.execution_options(populate_existing=True))
    if request is None:
        raise HTTPException(status_code=404, detail={"code": "ROOM_REQUEST_NOT_FOUND"})
    context = OrgContext(request.org_id, request.tenant_id, request.requester_user_id)
    if lock and not room_command_held(
        db, room_id, tenant_id=request.tenant_id, org_id=request.org_id
    ):
        await lock_room_command(db, context, room_id)
    room = await db.get(Room, room_id, populate_existing=True)
    if lock:
        request = await db.scalar(
            request_query.with_for_update().execution_options(populate_existing=True)
        )
    if room is None or request is None:
        raise HTTPException(status_code=404, detail={"code": "ROOM_REQUEST_NOT_FOUND"})
    return room, request, await features.load_stored(db, context)


def _cap(stored: features.Stored, key: str, pinned: int | None) -> int:
    current = features.numeric_limit(key, stored)
    return current if pinned is None else min(current, pinned)


def _cost_cap(stored: features.Stored, key: str, pinned: Decimal | None) -> Decimal:
    current = Decimal(features.numeric_limit(key, stored))
    return current if pinned is None else min(current, pinned)


def _deadline(request: RoomRequest, stored: features.Stored) -> datetime:
    current = _as_utc(request.created_at) + timedelta(
        seconds=features.numeric_limit(features.ROOM_MAX_ELAPSED_SECONDS, stored)
    )
    return (
        min(current, _as_utc(request.deadline_at)) if request.deadline_at is not None else current
    )


async def freeze_request_budget(db: AsyncSession, request: RoomRequest) -> None:
    """Pin the original request's limits. A later policy change can still tighten them."""
    _, request, stored = await _budget_rows(db, request.room_id, request.id, lock=True)
    request.max_assignments = _cap(stored, features.ROOM_MAX_ASSIGNMENTS, request.max_assignments)
    request.max_concurrent = _cap(stored, features.ROOM_MAX_CONCURRENT_RUNS, request.max_concurrent)
    request.max_runs = _cap(stored, features.ROOM_MAX_RUNS, request.max_runs)
    request.max_auto_streak = min(
        settings.inbox_auto_run_limit,
        _cap(stored, features.ROOM_MAX_AUTO_RUNS, request.max_auto_streak),
    )
    request.max_cost_usd = _cost_cap(
        stored, features.ROOM_MAX_REQUEST_COST_USD, request.max_cost_usd
    )
    request.deadline_at = _deadline(request, stored)
    await db.flush()


async def _check_spend_and_time(
    db: AsyncSession,
    room: Room,
    request: RoomRequest,
    stored: features.Stored,
    *,
    run_id: UUID | None = None,
    before_model: bool = False,
    model_id: UUID | None = None,
    prospective_assignment_id: UUID | None = None,
) -> None:
    if datetime.now(UTC) >= _deadline(request, stored):
        raise RoomBudgetExceeded("elapsed")
    request_spend = await room_spend(
        db, room_id=room.id, request_id=request.id, exclude_pending_run_id=run_id
    )
    if request_spend.priced_usd >= _cost_cap(
        stored, features.ROOM_MAX_REQUEST_COST_USD, request.max_cost_usd
    ):
        raise RoomBudgetExceeded("request_spend")
    total = await room_spend(db, room_id=room.id, exclude_pending_run_id=run_id)
    if total.priced_usd >= _cost_cap(stored, features.ROOM_MAX_SPEND_USD, room.spend_cap_usd):
        raise RoomBudgetExceeded("room_spend")
    if features.decide(features.ROOM_ALLOW_UNMEASURED_COST, stored).value is True:
        return
    if total.unpriced_count or total.pending_count:
        raise RoomBudgetExceeded("unmeasured_spend")
    if prospective_assignment_id is not None:
        # Defer a primary with no firm quote at dispatch. A refused first call must
        # not create a physical run wrongly attributed as missing provider usage.
        model_id = await db.scalar(
            select(Agent.model_id)
            .join(RoomAssignment, RoomAssignment.agent_id == Agent.id)
            .where(
                RoomAssignment.request_id == request.id,
                RoomAssignment.id == prospective_assignment_id,
            )
        )
    if before_model or prospective_assignment_id is not None:
        # A per-token tariff alone gives no binding pre-call total for a paid stream.
        # A model explicitly priced at zero in both directions needs no reservation.
        free_model = await db.scalar(
            select(Model.id).where(
                Model.id == model_id,
                Model.cost_per_input_token == 0,
                Model.cost_per_output_token == 0,
            )
        )
        if free_model is None:
            raise RoomBudgetExceeded("unquoted_model")


async def check_room_call_budget(
    db: AsyncSession,
    *,
    room_id: UUID,
    request_id: UUID,
    run_id: UUID | None = None,
    before_model: bool = False,
    model_id: UUID | None = None,
) -> None:
    """Fresh, nonmutating check for the current authorized physical call or continuation."""
    room, request, stored = await _budget_rows(db, room_id, request_id, lock=False)
    await _check_spend_and_time(
        db, room, request, stored, run_id=run_id, before_model=before_model, model_id=model_id
    )


async def check_router_budget(
    db: AsyncSession, *, room_id: UUID, request_id: UUID, model_id: UUID | None
) -> None:
    """Serialize with dispatch before recording a new, pre-assignment router obligation."""
    room, request, stored = await _budget_rows(db, room_id, request_id, lock=True)
    await _check_spend_and_time(db, room, request, stored, before_model=True, model_id=model_id)


async def check_assignment_budget(
    db: AsyncSession, request: RoomRequest, *, additional: int = 1
) -> None:
    """Reserve space for target attempts the caller inserts before releasing these locks."""
    if additional < 1:
        raise ValueError("additional must be positive")
    room, request, stored = await _budget_rows(db, request.room_id, request.id, lock=True)
    await _check_spend_and_time(db, room, request, stored)
    count = await db.scalar(
        select(func.count())
        .select_from(RoomAssignment)
        .where(RoomAssignment.request_id == request.id)
    )
    if (count or 0) + additional > _cap(
        stored, features.ROOM_MAX_ASSIGNMENTS, request.max_assignments
    ):
        raise RoomBudgetExceeded("assignment_limit")


async def _check_capacity(
    db: AsyncSession,
    request: RoomRequest,
    stored: features.Stored,
    *,
    assignment_id: UUID | None,
) -> int:
    last_number = await db.scalar(
        select(func.max(RoomAssignmentRun.request_run_number)).where(
            RoomAssignmentRun.request_id == request.id
        )
    )
    # A retention purge may erase the latest hidden run. Its physical charge remains
    # consumed by the root even if its conversation and provenance rows are removed.
    consumed = max(last_number or 0, request.run_count)
    if consumed >= _cap(stored, features.ROOM_MAX_RUNS, request.max_runs):
        raise RoomBudgetExceeded("run_limit")
    # Count reservations before a queue claim creates its actual run. Include active runs
    # finishing cancellation even if their old attempt has already lost its assignment slot.
    slots = select(RoomAssignment.id).where(
        RoomAssignment.request_id == request.id, RoomAssignment.status == "running"
    )
    active_runs = (
        select(RoomAssignmentRun.assignment_id)
        .join(ConversationRun, ConversationRun.id == RoomAssignmentRun.run_id)
        .where(
            RoomAssignmentRun.request_id == request.id,
            ConversationRun.status.in_(RUN_ACTIVE_STATUSES),
        )
    )
    if assignment_id is not None:
        slots = slots.where(RoomAssignment.id != assignment_id)
        active_runs = active_runs.where(RoomAssignmentRun.assignment_id != assignment_id)
    occupied = await db.scalar(
        select(func.count()).select_from(slots.union(active_runs).subquery())
    )
    if (occupied or 0) >= _cap(stored, features.ROOM_MAX_CONCURRENT_RUNS, request.max_concurrent):
        raise RoomBudgetExceeded("concurrent_runs")
    return consumed + 1


async def check_dispatch_budget(
    db: AsyncSession,
    request: RoomRequest,
    *,
    assignment_id: UUID | None = None,
    input_source: str | None = None,
) -> None:
    """Check capacity under the locks held until the caller has persisted the slot."""
    await _dispatch_budget(db, request, assignment_id, input_source, lock=True)


async def check_waiting_budget(
    db: AsyncSession,
    request: RoomRequest,
    *,
    assignment_id: UUID,
    input_source: str | None = None,
) -> None:
    """A maintenance sweep can inspect a held input before it becomes eligible to claim."""
    await _dispatch_budget(db, request, assignment_id, input_source, lock=False)


async def _dispatch_budget(
    db: AsyncSession,
    request: RoomRequest,
    assignment_id: UUID | None,
    input_source: str | None,
    *,
    lock: bool,
) -> None:
    room, request, stored = await _budget_rows(db, request.room_id, request.id, lock=lock)
    await _check_spend_and_time(db, room, request, stored, prospective_assignment_id=assignment_id)
    await _check_capacity(db, request, stored, assignment_id=assignment_id)
    if assignment_id is not None:
        assignment = await db.get(RoomAssignment, assignment_id)
        if assignment is None or assignment.request_id != request.id:
            raise HTTPException(status_code=409, detail={"code": "ROOM_ASSIGNMENT_CHANGED"})
        source = input_source or ("resume" if assignment.queue_priority else "chat")
        if input_source is None and source == "chat" and assignment.input_version is None:
            from app.authz.room_peer_sender import peer_sender

            if await peer_sender(db, assignment.id, assignment.room_id) is not None:
                source = ROOM_PEER_QUESTION
        if input_source is None and assignment.input_version is None and assignment.attempt_no > 1:
            from app.services.room_handoffs import handoff_command

            if await handoff_command(db, assignment) is not None:
                source = ROOM_HANDOFF
        if await _turn_kind(db, request, assignment, source, consume=False) == "automatic":
            await _check_automatic_turn(db, request, stored)


async def _turn_kind(
    db: AsyncSession,
    request: RoomRequest,
    assignment: RoomAssignment,
    source: str,
    *,
    consume: bool,
) -> str:
    # The inbox authenticates the assignment and any requester command. Reopening
    # an attempt reuses the admitted message, so it cannot reset the root a second time.
    if source == "resume":
        return "resume"
    if source == ROOM_HANDOFF:
        from app.services.room_handoffs import handoff_command

        command = await handoff_command(db, assignment)
        if command is None or command.actor_user_id != request.requester_user_id:
            raise HTTPException(status_code=409, detail={"code": "ROOM_RUN_INPUT_MISMATCH"})
        if (
            command.snapshot.get("plan_step") is not None
            or assignment.requester_supplement_consumed
        ):
            return "automatic"
        if consume:
            assignment.requester_supplement_consumed = True
        return "requester"
    if source == ROOM_PEER_QUESTION:
        return "automatic"
    if source != "chat":
        raise HTTPException(status_code=409, detail={"code": "ROOM_RUN_INPUT_MISMATCH"})
    if assignment.input_version is not None:
        from app.services.room_terminal_supplements import has_fresh_supplement

        if await has_fresh_supplement(db, request, assignment):
            if consume:
                # Persist with the physical claim. Run retention cannot make its
                # already admitted human input reset another turn's streak.
                assignment.requester_supplement_consumed = True
            return "requester"
    if assignment.attempt_no > 1:
        return "automatic"
    return "continuation" if request.initial_input_consumed else "requester"


async def _check_automatic_turn(
    db: AsyncSession, request: RoomRequest, stored: features.Stored
) -> None:
    limit = min(
        settings.inbox_auto_run_limit,
        _cap(stored, features.ROOM_MAX_AUTO_RUNS, request.max_auto_streak),
    )
    if request.auto_run_streak >= limit:
        raise RoomBudgetExceeded("auto_streak")
    if request.auto_run_streak and settings.inbox_auto_run_cost_limit > 0:
        recent = (
            select(RoomAssignmentRun.run_id, RoomAssignmentRun.request_run_number)
            .where(
                RoomAssignmentRun.request_id == request.id,
                RoomAssignmentRun.turn_kind == "automatic",
            )
            .order_by(RoomAssignmentRun.request_run_number.desc())
            .limit(request.auto_run_streak)
            .cte()
        )
        # A purged run in this streak has no longer got a per-run cost ledger. It cannot
        # be substituted by an earlier automatic turn, or silently charged as zero.
        first, count = (
            await db.execute(
                select(func.min(recent.c.request_run_number), func.count()).select_from(recent)
            )
        ).one()
        if first is None or count != request.auto_run_streak:
            raise RoomBudgetExceeded("auto_spend")
        preserved = await db.scalar(
            select(func.count())
            .select_from(RoomAssignmentRun)
            .where(
                RoomAssignmentRun.request_id == request.id,
                RoomAssignmentRun.request_run_number >= first,
            )
        )
        if preserved != request.run_count - first + 1:
            raise RoomBudgetExceeded("auto_spend")
        spent = await db.scalar(
            select(func.sum(TokenUsage.estimated_cost)).where(
                TokenUsage.room_request_id == request.id,
                or_(
                    TokenUsage.run_id.in_(select(recent.c.run_id)),
                    TokenUsage.auxiliary_run_id.in_(select(recent.c.run_id)),
                ),
            )
        )
        if spent is not None and spent >= Decimal(str(settings.inbox_auto_run_cost_limit)):
            raise RoomBudgetExceeded("auto_spend")


async def reserve_room_run_budget(
    db: AsyncSession,
    assignment: RoomAssignment,
    run: ConversationRun,
    *,
    input_id: UUID,
) -> RoomAssignmentRun:
    """Bind one claimed inbox row to one physical run and charge its original root once."""
    room, request, stored = await _budget_rows(
        db, assignment.room_id, assignment.request_id, lock=True
    )
    previous = await db.scalar(select(RoomAssignmentRun).where(RoomAssignmentRun.run_id == run.id))
    if previous is not None and (previous.assignment_id, previous.input_id) == (
        assignment.id,
        input_id,
    ):
        return previous

    current = await db.get(RoomAssignment, assignment.id, populate_existing=True)
    if (
        previous is not None
        or current is None
        or not current.is_current
        or current.binding_id is None
    ):
        raise HTTPException(status_code=409, detail={"code": "ROOM_ASSIGNMENT_CHANGED"})
    assignment = current
    source = await db.scalar(claimed_room_input_source(request, assignment, run, input_id))
    if (
        source is None
        or run.user_id != request.requester_user_id
        or run.agent_id != assignment.agent_id
        or run.run_source != ("TRIGGER" if request.automation_event_id else "CHAT")
        or run.source != ("chat" if source in (ROOM_HANDOFF, ROOM_PEER_QUESTION) else source)
    ):
        raise HTTPException(status_code=409, detail={"code": "ROOM_RUN_INPUT_MISMATCH"})

    await _check_spend_and_time(db, room, request, stored, prospective_assignment_id=assignment.id)
    number = await _check_capacity(db, request, stored, assignment_id=assignment.id)
    kind = await _turn_kind(db, request, assignment, source, consume=True)
    if kind == "requester":
        request.initial_input_consumed = True
        request.auto_run_streak = 0
    elif kind == "automatic":
        await _check_automatic_turn(db, request, stored)
        request.auto_run_streak += 1

    from app.services.room_result_grade import physical_output_eligible

    public_output = await physical_output_eligible(db, assignment, request, run)
    metadata = run.metadata_json or {}
    admission = metadata.get(ADMISSION_METADATA_KEY)
    if isinstance(admission, dict) and admission.get("surface") == "room_text":
        run.metadata_json = {**metadata, ROOM_CONTROL_METADATA_KEY: ROOM_CONTROL_VERSION}
    request.run_count = number
    binding = RoomAssignmentRun(
        org_id=request.org_id,
        tenant_id=request.tenant_id,
        room_id=room.id,
        request_id=request.id,
        task_id=assignment.task_id,
        assignment_id=assignment.id,
        binding_id=assignment.binding_id,
        conversation_id=run.conversation_id,
        run_id=run.id,
        input_id=input_id,
        parent_run_id=run.parent_run_id,
        request_run_number=number,
        turn_kind=kind,
        room_output_public_eligible=public_output,
    )
    db.add(binding)
    await db.flush()
    return binding
