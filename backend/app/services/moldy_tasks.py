"""Start a bounded self task from one already accepted, private text instruction."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, literal, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_input_scope import owned_input_predicate
from app.authz.conversation_scope import require_private_conversation
from app.authz.independent_job_authority import authorize_self_task
from app.authz.moldy_turns import WAITING
from app.authz.org_context import OrgContext
from app.authz.organization_execution_locks import lock_run_capacity
from app.authz.private_actor import require_private_actor
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import current_web_ingress_policy
from app.database import is_postgres
from app.error_codes import conversation_not_found
from app.exceptions import ConflictError
from app.feature_settings import ASYNC_MAX_OPEN, effective_limit
from app.guardrails.pinning import admission_policy_for_input
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.independent_chat_job import IndependentChatJob
from app.models.moldy import MoldyRequest, MoldyStep, MoldyWork
from app.models.organization import Tenant
from app.schemas.independent_chat_job import IndependentJobCreate
from app.schemas.moldy import MainContext, StepView, WorkAction, WorkPage, WorkRequest, WorkView
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.independent_job_runs import describe_readable_jobs, open_agent_task_count
from app.services.independent_jobs import AcceptedJob, owned_run, persist_authorized_job
from app.services.moldy_context import resolve_main_target, stale_context
from app.services.moldy_sessions import owner
from app.services.moldy_work_target import changed, retired_work_receipt
from app.tenancy.limit_capacity import active_run_count
from app.tenancy.limit_usage import int_limit


@dataclass(frozen=True)
class Instruction:
    source: UUID
    revision: int
    text: str
    policy: str


async def instruction(db: AsyncSession, ctx: OrgContext, run: ConversationRun) -> Instruction:
    row = await db.scalar(
        select(ConversationRunInput)
        .where(
            owned_input_predicate(ctx),
            ConversationRunInput.conversation_id == run.conversation_id,
            ConversationRunInput.agent_id == run.agent_id,
            ConversationRunInput.run_id == run.id,
            ConversationRunInput.source == "chat",
            ConversationRunInput.status == "claimed",
        )
        .execution_options(populate_existing=True)
    )
    if row is None or row.attachment_ids or row.web_change_id is not None:
        raise changed()
    payload = row.input_payload
    messages = payload.get("messages")
    if (
        not isinstance(messages, list)
        or len(messages) != 1
        or any("resource_context" in key for key in payload)
    ):
        raise changed()
    last = messages[0]
    if not isinstance(last, dict) or last.get("role") != "user":
        raise changed()
    text = last.get("content")
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 16000:
        raise changed()
    policy = await current_web_ingress_policy(db, ctx.tenant_id)
    original = admission_policy_for_input(row, ctx)
    if original and original.mode != "off" and (original.version not in policy.accepted_versions()):
        raise GateRejected(GateReason.STALE_POLICY)
    if policy.mode != "off" and not settings.conversation_gate_web_enabled:
        raise GateRejected(GateReason.ROLLOUT_PAUSED)
    return Instruction(row.id, row.revision, text, policy.version)


async def latest_instruction(db: AsyncSession, ctx: OrgContext, cid: UUID) -> UUID | None:
    from app.authz.conversation_run_scope import private_run_predicate

    run = await db.scalar(
        select(ConversationRun)
        .where(private_run_predicate(ctx), ConversationRun.conversation_id == cid)
        .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
        .limit(1)
    )
    if not run or run.source != "chat" or run.status != "completed" or run.run_source != "CHAT":
        return None
    try:
        await instruction(db, ctx, run)
    except (ConflictError, GateRejected):
        return None
    return run.id


@dataclass(frozen=True)
class WaitingTurn:
    agent_id: UUID


async def available_places(db: AsyncSession, ctx: OrgContext) -> tuple[int | None, bool]:
    if is_postgres(db):
        await lock_run_capacity(db, ctx.tenant_id)
    limits = await db.scalar(select(Tenant.limits).where(Tenant.id == ctx.tenant_id))
    cap = int_limit((limits or {}).get("concurrent_run_limit"))
    if cap is None:
        return None, True
    if cap == 0:
        raise ConflictError("MOLDY_TASK_UNAVAILABLE", "회사에서 실행을 제한했어요.")
    used = await active_run_count(db, ctx.tenant_id)
    return cap, used < (cap if cap <= 1 else cap - 1)


async def start_task(
    db: AsyncSession, ctx: OrgContext, data: WorkRequest, *, waiting_id: UUID | None = None
) -> tuple[WorkView, AcceptedJob | WaitingTurn | None]:
    retired = False
    try:
        await resolve_main_target(db, ctx, data.conversation_id, data.main)
    except ConflictError as exc:
        if exc.code != "MOLDY_CONTEXT_CHANGED" or waiting_id is not None:
            raise
        source, accepted_request = await retired_work_receipt(
            db, ctx, data.main, data.operation, data.request_id
        )
        if source != data.conversation_id or accepted_request.request_hash != ag_ui_request_digest(
            data.model_dump(mode="json")
        ):
            raise changed() from exc
        retired = True
    parent = await require_private_conversation(db, data.conversation_id, ctx)
    run = await owned_run(db, parent.id, data.typed_args.instruction_ref, ctx)
    if (
        not run.agent_id
        or parent.agent_id != run.agent_id
        or parent.source != "ui"
        or parent.side_chat_parent_id
        or run.run_source != "CHAT"
        or run.source != "chat"
    ):
        raise conversation_not_found()
    if run.status != "completed":
        raise changed()
    before = await instruction(db, ctx, run)
    policy = await current_web_ingress_policy(db, ctx.tenant_id)
    if policy.version != before.policy:
        raise changed()
    safe = await inspect_text(policy, before.text)
    delegate = data.typed_args.delegation
    if delegate:
        from app.authz.independent_job_authority import authorize_independent_target
        from app.authz.runtime import runtime_authz
        from app.services.moldy_delegations import researcher

        if delegate.target_id == run.agent_id:
            raise conversation_not_found()
        await researcher(db, ctx, delegate.target_id, runtime_authz())
        _, digest = await authorize_independent_target(db, run, ctx, delegate.target_id)
    else:
        digest = await authorize_self_task(db, run, ctx)
    await resolve_main_target(db, ctx, parent.id, data.main, lock=True, replay=retired)
    run = await owned_run(db, parent.id, run.id, ctx, lock=True)
    if run.status != "completed" or await instruction(db, ctx, run) != before:
        raise stale_context()
    expected = ag_ui_request_digest(data.model_dump(mode="json"))
    prior = await db.scalar(
        select(MoldyRequest).where(
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.operation == data.operation,
            MoldyRequest.request_id == data.request_id,
        )
    )
    if not parent.agent_id:
        raise conversation_not_found()
    admission = ag_ui_request_digest([expected, str(before.source), before.revision, digest])
    turn = None
    if retired and prior is None:
        raise stale_context()
    if prior:
        if prior.request_hash != expected:
            raise changed()
        if waiting_id is None:
            return await work_detail(db, ctx, prior.target_id), None
        if waiting_id != prior.target_id:
            raise changed()
        turn = (
            await db.execute(
                select(MoldyWork, MoldyStep)
                .join(MoldyStep, MoldyStep.work_id == MoldyWork.id)
                .where(
                    private_scope_predicate(MoldyWork, ctx),
                    private_scope_predicate(MoldyStep, ctx),
                    MoldyWork.id == waiting_id,
                    MoldyWork.state.in_(WAITING),
                    MoldyStep.independent_job_id.is_(None),
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        if turn is None:
            return await work_detail(db, ctx, waiting_id), None
        if turn[1].args_hash != admission or turn[1].policy_ref != before.policy:
            raise stale_context()
    elif (
        waiting_id
        or data.main.checkpoint_id
        or await latest_instruction(db, ctx, parent.id) != run.id
    ):
        raise changed()

    from app.services.moldy_access_run import require_main_action

    await require_main_action(db, ctx, "delegate" if delegate else "work", run=run)
    if not turn:
        from app.services.moldy_proposals import verify_action

        await verify_action(
            db,
            ctx,
            parent.id,
            data.main,
            data.request_id,
            "delegate" if delegate else "self",
            source=run.id,
            target=delegate.target_id if delegate else None,
        )
    if delegate and not turn:
        from app.services.moldy_delegations import confirm_research

        await confirm_research(db, ctx, data, before, parent.agent_id, safe)
    cap, available = await available_places(db, ctx)
    if not turn:
        waiting = await db.scalar(
            select(func.count())
            .select_from(MoldyWork)
            .where(
                private_scope_predicate(MoldyWork, ctx),
                MoldyWork.conversation_id == data.main.main_conversation_id,
                MoldyWork.state.in_(WAITING),
            )
        )
        if (waiting or 0) + await open_agent_task_count(
            db, parent.id, ctx
        ) >= await effective_limit(db, ASYNC_MAX_OPEN, ctx):
            raise ConflictError("MOLDY_TASK_LIMIT", "진행 중인 업무가 끝나면 다시 시도해 주세요.")
    if turn and not available:
        return await work_detail(db, ctx, waiting_id or turn[0].id), None
    accepted = None
    if cap is None or turn:
        job_data = IndependentJobCreate(
            target_id=delegate.target_id if delegate else parent.agent_id,
            request_id=data.request_id,
            instruction=safe,
        )
        accepted = await persist_authorized_job(db, parent, run, job_data, ctx, None, digest)
        if settings.inbox_agent_sources_enabled:
            accepted.job.notify_parent = True
            accepted.job.result_owed = True
    if turn and accepted:
        pending, step = turn
        pending.state = step.state = "running"
        pending.revision += 1
        step.independent_job_id = accepted.job.id
        await db.flush()
        return await work_detail(db, ctx, pending.id), accepted

    state = "running" if accepted else "waiting_serial" if cap == 1 else "waiting_capacity"
    work = MoldyWork(
        created_at=datetime.now(UTC),
        **owner(ctx),
        conversation_id=data.main.main_conversation_id,
        main_generation=data.main.main_generation,
        execution_mode="delegated" if delegate else "self",
        operation=data.operation,
        state=state,
    )
    db.add(work)
    await db.flush()
    db.add_all(
        [
            MoldyStep(
                **owner(ctx),
                work_id=work.id,
                step_key="research",
                state=state,
                original_run_id=run.id,
                independent_job_id=accepted.job.id if accepted else None,
                source_ref=before.source,
                args_ref=delegate.confirmation_id if delegate else None,
                policy_ref=before.policy,
                args_hash=admission,
                target_version=str(data.main.context_revision),
            ),
            MoldyRequest(
                **owner(ctx),
                operation=data.operation,
                request_id=data.request_id,
                request_hash=expected,
                execution_request_id=delegate.target_id if delegate else None,
                target_id=work.id,
                main_generation=data.main.main_generation,
            ),
        ]
    )
    await db.flush()
    return await work_detail(db, ctx, work.id), accepted or WaitingTurn(parent.agent_id)


async def work_detail(db: AsyncSession, ctx: OrgContext, work_id: UUID) -> WorkView:
    await require_private_actor(db, ctx)
    detail = (await _visible_work(db, ctx, [work_id])).get(work_id)
    if not detail:
        raise conversation_not_found()
    return detail


async def _visible_work(
    db: AsyncSession, ctx: OrgContext, work_ids: list[UUID]
) -> dict[UUID, WorkView]:
    result: dict[UUID, WorkView] = {}
    unassigned = (
        await db.execute(
            select(MoldyWork, MoldyStep)
            .join(MoldyStep, MoldyStep.work_id == MoldyWork.id)
            .where(
                private_scope_predicate(MoldyWork, ctx),
                private_scope_predicate(MoldyStep, ctx),
                MoldyWork.id.in_(work_ids),
                MoldyWork.operation == "task.start",
                MoldyWork.execution_mode.in_(("self", "delegated")),
                MoldyStep.independent_job_id.is_(None),
                MoldyWork.state.in_((*WAITING, "failed", "canceled")),
            )
        )
    ).all()
    for pending, pending_step in unassigned:
        if not pending_step.original_run_id:
            continue
        waiting = pending.state in WAITING
        result[pending.id] = WorkView(
            created_at=pending.created_at,
            work_id=pending.id,
            revision=pending.revision,
            operation=pending.operation,
            state="queued" if waiting else pending.state,
            reason_code="unavailable"
            if pending_step.error_code == "MOLDY_TASK_UNAVAILABLE"
            else None,
            waiting_for=("serial" if pending.state == "waiting_serial" else "capacity")
            if waiting
            else None,
            steps=[
                StepView(
                    step_id=pending_step.id,
                    state=pending.state,
                    original_run_id=pending_step.original_run_id,
                    independent_job_id=None,
                )
            ],
            allowed_actions=["cancel"] if waiting else [],
        )
    records = (
        await db.execute(
            select(MoldyWork, MoldyStep, IndependentChatJob)
            .join(MoldyStep, MoldyStep.work_id == MoldyWork.id)
            .join(IndependentChatJob, IndependentChatJob.id == MoldyStep.independent_job_id)
            .where(
                private_scope_predicate(MoldyWork, ctx),
                private_scope_predicate(MoldyStep, ctx),
                private_scope_predicate(IndependentChatJob, ctx),
                MoldyWork.id.in_(work_ids),
                MoldyWork.operation == "task.start",
                MoldyStep.original_run_id == IndependentChatJob.parent_run_id,
            )
        )
    ).all()
    if not records:
        return result
    from app.services.moldy_work_updates import enabled

    statuses = {
        job.id: job for job in await describe_readable_jobs(db, [job for _, _, job in records], ctx)
    }
    updates = bool(statuses) and await enabled(db, ctx)
    for work, step, job in records:
        visible = statuses.get(job.id)
        if visible is None:
            continue
        state = visible.status
        reason = None
        if job.timed_out_at and state == "canceled":
            reason = "timeout"
        elif state == "failed" and visible.reason_code in ("quota_exceeded", "unavailable"):
            reason = visible.reason_code
        actions = ["cancel"] if state in ("queued", "running", "waiting_for_approval") else []
        if state in ("queued", "running") and updates:
            actions.append("update")
        result[work.id] = WorkView(
            created_at=work.created_at,
            task_title=visible.task_title,
            work_id=work.id,
            revision=work.revision,
            operation=work.operation,
            state=state,
            reason_code=reason,
            steps=[
                StepView(
                    step_id=step.id,
                    state=state,
                    original_run_id=job.parent_run_id,
                    independent_job_id=job.id,
                )
            ],
            allowed_actions=actions,
            instruction_revision=work.instruction_revision,
        )
    from app.services.moldy_results import attach_status

    await attach_status(db, ctx, result)
    return result


async def work_page(
    db: AsyncSession, ctx: OrgContext, cursor: UUID | None, *, main: MainContext | None = None
) -> WorkPage:
    await require_private_actor(db, ctx)
    query = select(MoldyWork).where(
        private_scope_predicate(MoldyWork, ctx), MoldyWork.operation == "task.start"
    )
    if main:
        query = query.where(
            MoldyWork.conversation_id == main.main_conversation_id,
            MoldyWork.main_generation == main.main_generation,
        )
    if cursor is not None:
        anchor = await db.scalar(query.where(MoldyWork.id == cursor))
        if not anchor:
            raise conversation_not_found()
        query = query.where(
            tuple_(MoldyWork.updated_at, MoldyWork.id)
            < tuple_(literal(anchor.updated_at), literal(anchor.id))
        )
    items: list[WorkView] = []
    order = query.order_by(MoldyWork.updated_at.desc(), MoldyWork.id.desc())
    batch = order
    while True:
        rows = (await db.scalars(batch.limit(40))).all()
        visible = await _visible_work(db, ctx, [row.id for row in rows]) if rows else {}
        for row in rows:
            item = visible.get(row.id)
            if item is None:
                continue
            if main and item.state not in ("queued", "running", "waiting_for_approval"):
                continue
            if len(items) == (10 if main else 20):
                await require_private_actor(db, ctx)
                return WorkPage(items=items, next_cursor=items[-1].work_id)
            items.append(item)
        if len(rows) < 40:
            await require_private_actor(db, ctx)
            return WorkPage(items=items, next_cursor=None)
        last = rows[-1]
        batch = order.where(
            tuple_(MoldyWork.updated_at, MoldyWork.id)
            < tuple_(literal(last.updated_at), literal(last.id))
        )


async def apply_action(
    db: AsyncSession, ctx: OrgContext, work_id: UUID, data: WorkAction
) -> tuple[WorkView, UUID | None, bool]:
    from app.services.independent_job_cancellation import (
        get_cancelable_job,
        request_job_cancellation,
    )
    from app.services.moldy_sessions import address_for, profile_for

    await require_private_actor(db, ctx)
    profile = await profile_for(db, ctx, lock=True)
    if not profile:
        raise conversation_not_found()
    address = await address_for(db, ctx, profile)
    if not address.execution_conversation_id:
        raise conversation_not_found()
    if address.main_conversation_id != data.main.main_conversation_id:
        raise conversation_not_found()
    if address.main_generation != data.main.main_generation:
        raise changed()
    retired = (
        address.context_revision != data.main.context_revision
        or address.checkpoint_id != data.main.checkpoint_id
    )
    if retired:
        _, accepted_request = await retired_work_receipt(
            db, ctx, data.main, f"task.{data.action}", data.action_id
        )
        if accepted_request.target_id != work_id:
            raise changed()
    work = await db.scalar(
        select(MoldyWork)
        .where(
            private_scope_predicate(MoldyWork, ctx),
            MoldyWork.id == work_id,
            MoldyWork.main_generation == data.main.main_generation,
            MoldyWork.conversation_id == data.main.main_conversation_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not work:
        raise conversation_not_found()
    if data.action not in ("cancel", "mark_read"):
        raise changed()
    expected = ag_ui_request_digest(
        {"id": str(work_id), **data.model_dump(mode="json", exclude={"change_text", "input_ref"})}
    )
    prior = await db.scalar(
        select(MoldyRequest).where(
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.operation == f"task.{data.action}",
            MoldyRequest.request_id == data.action_id,
        )
    )
    view = await work_detail(db, ctx, work_id)
    if prior is not None:
        if prior.request_hash != expected or prior.target_id != work_id:
            raise changed()
        return view, None, False
    if retired:
        raise stale_context()
    step = view.steps[0]
    if (
        view.revision != data.expected_revision
        or step.step_id != data.step_id
        or data.action not in view.allowed_actions
    ):
        raise changed()
    stop = None
    if data.action == "mark_read":
        from app.services.moldy_results import acknowledge

        await acknowledge(db, ctx, work)
    elif step.independent_job_id is None:
        pending_step = await db.scalar(
            select(MoldyStep).where(
                private_scope_predicate(MoldyStep, ctx),
                MoldyStep.id == step.step_id,
                MoldyStep.work_id == work.id,
                MoldyStep.independent_job_id.is_(None),
            )
        )
        if not pending_step or work.state not in WAITING:
            raise changed()
        pending_step.state = work.state = "canceled"
    else:
        from app.authz.moldy_tasks import continued_execution

        parent = await db.scalar(
            select(IndependentChatJob.parent_conversation_id)
            .join(MoldyStep, MoldyStep.independent_job_id == IndependentChatJob.id)
            .where(
                private_scope_predicate(IndependentChatJob, ctx),
                private_scope_predicate(MoldyStep, ctx),
                IndependentChatJob.id == step.independent_job_id,
                MoldyStep.id == step.step_id,
                MoldyStep.work_id == work.id,
                MoldyStep.original_run_id == IndependentChatJob.parent_run_id,
            )
        )
        if not parent or (
            parent != address.execution_conversation_id
            and await continued_execution(db, ctx, parent) != address.execution_conversation_id
        ):
            raise conversation_not_found()
        job = await get_cancelable_job(db, parent, step.independent_job_id, ctx)

        stop = await request_job_cancellation(db, job, ctx)
        if job.cancel_requested_at is None:
            raise changed()
        work.state = "canceling"
    work.revision += 1
    db.add(
        MoldyRequest(
            **owner(ctx),
            operation=f"task.{data.action}",
            request_id=data.action_id,
            request_hash=expected,
            target_id=work.id,
            main_generation=data.main.main_generation,
        )
    )
    await db.flush()
    return await work_detail(db, ctx, work_id), stop, True
