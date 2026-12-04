"""Named system entrances into one room assignment's private conversation."""

from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import SessionTransaction

from app.agent_runtime.identity import AgentRunSource, resolve_agent_run_identity
from app.authz.conversation_agent_checks import current_authz
from app.authz.execution_transaction_tracker import current_state
from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.room_execution_actor import load_room_work_actor, require_room_writable
from app.authz.room_execution_context import _ISSUER, RoomExecutionContext
from app.authz.room_execution_provenance import (
    ApprovalStage,
    ExecutionEntry,
    load_execution_rows,
    load_run_control_version,
)
from app.authz.service import AuthzService
from app.models.agent import Agent
from app.models.room import Room, RoomMemberPeriod
from app.services.room_work_budget import check_room_call_budget


@dataclass(slots=True)
class _Preflights:
    transaction: SessionTransaction
    savepoint_generation: int
    services: dict[RoomExecutionContext, tuple[AuthzService, int]] = field(default_factory=dict)


def _current_preflights(db: AsyncSession) -> _Preflights | None:
    transaction = db.sync_session.get_transaction()
    checks = db.info.get("room_execution_preflights")
    if isinstance(checks, _Preflights) and checks.transaction is transaction:
        state = current_state(db)
        if state is not None and state.savepoint_generation == checks.savepoint_generation:
            return checks
    return None


def room_execution_preflight_current(db: AsyncSession, context: RoomExecutionContext) -> bool:
    checks = _current_preflights(db)
    return checks is not None and context in checks.services


def room_preflight_authz(db: AsyncSession, context: RoomExecutionContext) -> AuthzService:
    checks = _current_preflights(db)
    if checks is None or context.access != "execute" or context not in checks.services:
        raise room_not_found()
    return checks.services[context][0]


def _remember(
    db: AsyncSession, context: RoomExecutionContext, service: AuthzService, epoch: int
) -> None:
    checks = _current_preflights(db)
    if checks is None:
        transaction = db.sync_session.get_transaction()
        state = current_state(db)
        if transaction is None or state is None:
            # The caller may still read an authorized receipt after rolling back a savepoint.
            # Only the gateway's intact transaction may reuse the external decision.
            return
        checks = _Preflights(transaction, state.savepoint_generation)
        db.info["room_execution_preflights"] = checks
    checks.services[context] = (service, epoch)


async def require_room_work_actor(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    agent_id: UUID,
    *,
    retained: bool = False,
    authz: AuthzService | None = None,
) -> tuple[Room, RoomMemberPeriod, Agent]:
    """Admission checks before there is a hidden conversation or an assignment binding."""
    state = await load_room_work_actor(db, actor, room_id, agent_id, authz or current_authz())
    if not retained:
        require_room_writable(state)
    return state.room, state.period, state.agent


async def _resolve(
    db: AsyncSession,
    entry: ExecutionEntry,
    *,
    actor: OrgContext | None = None,
    conversation_id: UUID | None = None,
    input_id: UUID | None = None,
    authz: AuthzService | None = None,
    local_only: bool = False,
    expected_epoch: int | None = None,
    before_model: bool = False,
    before_tool: bool = False,
    model_id: UUID | None = None,
) -> RoomExecutionContext:
    rows = await load_execution_rows(db, entry)
    assignment, request, binding = rows.assignment, rows.request, rows.binding
    if isinstance(actor, RoomExecutionContext) and (
        actor.assignment_id != assignment.id
        or actor.binding_id != binding.id
        or actor.conversation_id != binding.conversation_id
    ):
        raise room_not_found()
    requester = OrgContext(assignment.org_id, assignment.tenant_id, request.requester_user_id)
    if actor is not None and (actor.org_id, actor.tenant_id, actor.user_id) != (
        requester.org_id,
        requester.tenant_id,
        requester.user_id,
    ):
        raise room_not_found()
    if conversation_id is not None and conversation_id != binding.conversation_id:
        raise room_not_found()
    if input_id is not None and input_id != rows.input_id:
        raise room_not_found()
    service = authz or current_authz()
    state = await load_room_work_actor(
        db,
        requester,
        assignment.room_id,
        assignment.agent_id,
        service,
        local_only=local_only,
        include_policy=False,
    )
    if (
        state.period.id != request.member_period_id
        or state.roster.id != assignment.room_agent_id
        or (expected_epoch is not None and expected_epoch != state.authz_epoch)
        or (
            entry.stage != "history"
            and assignment.room_work_generation != state.room.work_generation
        )
    ):
        raise room_not_found()
    automation = None
    if request.automation_event_id is not None:
        from app.services.room_automation_grants import execution_grant, grant_terms

        automation = await execution_grant(
            db, request, assignment, executing=entry.stage != "history"
        )
        if before_model or before_tool:
            observed = await grant_terms(
                db,
                requester,
                request.room_id,
                assignment.agent_id,
                {UUID(key) for key in automation.allowed_credential_ids},
                automation.max_cost_usd,
                service,
            )
            if observed != (
                automation.member_period_id,
                automation.room_agent_id,
                automation.consent_digest,
            ):
                raise room_not_found()
    identity = resolve_agent_run_identity(
        agent_id=state.agent.id,
        agent_owner_user_id=state.agent.user_id,
        runtime_name=state.agent.runtime_name,
        identity_mode=state.agent.identity_mode,
        source=AgentRunSource.TRIGGER if automation else AgentRunSource.CHAT,
        caller_user_id=None if automation else requester.user_id,
    )
    if (
        assignment.identity_mode != identity.identity_mode
        or assignment.credential_subject_user_id != identity.credential_subject_user_id
    ):
        raise room_not_found()
    run = rows.run
    if run is not None and (
        run.run_source != identity.source.value.upper()
        or run.invoker_type != ("schedule" if automation else "user")
        or run.on_behalf_of_user_id != identity.credential_subject_user_id
        or run.resource_owner_user_id != identity.agent_owner_user_id
        or run.credential_subject_user_id != identity.credential_subject_user_id
    ):
        raise room_not_found()
    access = "execute"
    if entry.kind in ("approval", "question") and entry.stage in ("decision", "history"):
        access = entry.stage
    if access == "execute":
        draining = (
            entry.kind == "run"
            and assignment.status == "running"
            and run is not None
            and run.status == "running"
            and run.is_active
        )
        require_room_writable(state, draining=draining)
        if (before_model or before_tool) and (
            not draining or assignment.wait_reason is not None or assignment.hold_reason is not None
        ):
            raise room_not_found()
        if (before_model or before_tool) and assignment.input_version is None:
            from app.services.room_peer_child import recheck_peer_child

            if assignment.attempt_no > 1:
                from app.services.room_handoffs import handoff_command, handoff_input

                if (command := await handoff_command(db, assignment)) is not None:
                    await handoff_input(db, requester, assignment, command, service)
            await recheck_peer_child(db, requester, assignment, service)
        await check_room_call_budget(
            db,
            room_id=state.room.id,
            request_id=request.id,
            run_id=run.id if run else None,
            before_model=before_model,
            model_id=model_id,
        )
        if assignment.instruction_version_id is not None:
            from app.conversation_gate.room_instructions import check_instruction_pin

            await check_instruction_pin(db, assignment, lock_policy=local_only)
    context = RoomExecutionContext(
        issuer=_ISSUER,
        automation_event_id=request.automation_event_id,
        allowed_connection_ids=",".join(automation.allowed_credential_ids) if automation else None,
        org_id=state.actor.org_id,
        tenant_id=state.actor.tenant_id,
        user_id=state.actor.user_id,
        is_super_user=state.actor.is_super_user,
        room_id=state.room.id,
        request_id=request.id,
        task_id=assignment.task_id,
        assignment_id=assignment.id,
        attempt_no=assignment.attempt_no,
        instruction_version_id=assignment.instruction_version_id,
        control_version=await load_run_control_version(db, run) if run is not None else None,
        binding_id=binding.id,
        conversation_id=binding.conversation_id,
        agent_id=assignment.agent_id,
        room_agent_id=state.roster.id,
        member_period_id=state.period.id,
        agent_owner_user_id=identity.agent_owner_user_id,
        identity_mode=identity.identity_mode,
        credential_subject_user_id=identity.credential_subject_user_id,
        policy_version=assignment.policy_version,
        policy_hash=assignment.policy_hash,
        input_id=rows.input_id,
        run_id=run.id if run else None,
        approval_id=rows.approval.id if rows.approval else None,
        question_id=entry.id if entry.kind == "question" else None,
        access=access,
    )
    if not local_only:
        _remember(db, context, service, state.authz_epoch)
    return context


async def room_context_for_assignment(
    db: AsyncSession,
    assignment_id: UUID,
    *,
    actor: OrgContext | None = None,
    conversation_id: UUID | None = None,
    authz: AuthzService | None = None,
) -> RoomExecutionContext:
    return await _resolve(
        db,
        ExecutionEntry("assignment", assignment_id),
        actor=actor,
        conversation_id=conversation_id,
        authz=authz,
    )


async def room_context_for_input(
    db: AsyncSession,
    input_id: UUID,
    *,
    actor: OrgContext | None = None,
    conversation_id: UUID | None = None,
    authz: AuthzService | None = None,
) -> RoomExecutionContext:
    return await _resolve(
        db,
        ExecutionEntry("input", input_id),
        actor=actor,
        conversation_id=conversation_id,
        authz=authz,
    )


async def room_context_for_run(
    db: AsyncSession,
    run_id: UUID,
    *,
    actor: OrgContext | None = None,
    conversation_id: UUID | None = None,
    input_id: UUID | None = None,
    authz: AuthzService | None = None,
) -> RoomExecutionContext:
    return await _resolve(
        db,
        ExecutionEntry("run", run_id),
        actor=actor,
        conversation_id=conversation_id,
        input_id=input_id,
        authz=authz,
    )


async def room_context_for_approval(
    db: AsyncSession,
    approval_id: UUID,
    *,
    actor: OrgContext | None = None,
    conversation_id: UUID | None = None,
    stage: ApprovalStage = "decision",
    authz: AuthzService | None = None,
) -> RoomExecutionContext:
    return await _resolve(
        db,
        ExecutionEntry("approval", approval_id, stage),
        actor=actor,
        conversation_id=conversation_id,
        authz=authz,
    )


async def room_context_for_question(
    db: AsyncSession,
    wait_id: UUID,
    *,
    actor: OrgContext | None = None,
    conversation_id: UUID | None = None,
    stage: ApprovalStage = "decision",
    authz: AuthzService | None = None,
) -> RoomExecutionContext:
    return await _resolve(
        db,
        ExecutionEntry("question", wait_id, stage),
        actor=actor,
        conversation_id=conversation_id,
        authz=authz,
    )


def _entry(context: RoomExecutionContext) -> ExecutionEntry:
    stage: ApprovalStage = "resume" if context.access == "execute" else context.access
    if context.approval_id is not None:
        return ExecutionEntry("approval", context.approval_id, stage)
    if context.question_id is not None:
        return ExecutionEntry("question", context.question_id, stage)
    if context.run_id is not None:
        return ExecutionEntry("run", context.run_id)
    if context.input_id is not None:
        return ExecutionEntry("input", context.input_id)
    return ExecutionEntry("assignment", context.assignment_id)


async def recheck_room_execution(
    db: AsyncSession,
    context: RoomExecutionContext,
    *,
    authz: AuthzService | None = None,
    before_model: bool = False,
    before_tool: bool = False,
    model_id: UUID | None = None,
) -> RoomExecutionContext:
    if not isinstance(context, RoomExecutionContext) or context.access != "execute":
        raise room_not_found()
    fresh = await _resolve(
        db,
        _entry(context),
        actor=context,
        authz=authz,
        before_model=before_model,
        before_tool=before_tool,
        model_id=model_id,
    )
    if fresh != context:
        raise room_not_found()
    return fresh


async def recheck_room_execution_locked(
    db: AsyncSession,
    context: RoomExecutionContext,
) -> RoomExecutionContext:
    """Under canonical DB locks check SQL facts against this transaction's FGA preflight."""
    checks = _current_preflights(db)
    if checks is None or context.access != "execute" or context not in checks.services:
        raise room_not_found()
    service, epoch = checks.services[context]
    fresh = await _resolve(
        db, _entry(context), actor=context, authz=service, local_only=True, expected_epoch=epoch
    )
    if fresh != context:
        raise room_not_found()
    return fresh
