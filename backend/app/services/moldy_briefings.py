from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from uuid import UUID, uuid4, uuid5
from zoneinfo import ZoneInfoNotFoundError

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.emergency import refuse_run
from app.authz.conversation_agent_checks import require_agent_run
from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof, lock_row
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.authz.trigger_scope import personal_trigger_predicate, trigger_runs_of_owner
from app.conversation_gate.policy import current_web_ingress_policy
from app.credentials.calendar_read import account, calendar_reader, calendars
from app.error_codes import conversation_not_found
from app.exceptions import AppError, ValidationError
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.moldy import (
    MoldyConfirmation,
    MoldyOutbox,
    MoldyProfile,
    MoldyRequest,
    MoldyStep,
    MoldyWork,
)
from app.schemas.moldy import (
    BriefingPlan,
    BriefingRequest,
    BriefingResponse,
    BriefingStatus,
    CalendarChoice,
)
from app.services.ag_ui_request_digest import ag_ui_request_digest as digest
from app.services.moldy_calendar import next_firing
from app.services.moldy_context import resolve_main_target
from app.services.moldy_sessions import _agent_model, _models, owner, profile_for
from app.services.moldy_work_target import changed
from app.services.trigger_control_service import (
    _ensure_agent_fixed_for_trigger,
    _ensure_under_schedule_limit,
)
from app.services.trigger_schedule_service import (
    find_in_flight_run,
    finish_trigger_run,
    start_trigger_run,
    sync_scheduler_for_trigger,
)

KEY = "moldy_calendar_v1"
READ_WINDOW = timedelta(minutes=30)


def now_utc() -> datetime:
    return datetime.now(UTC)


def next_at(plan: BriefingPlan, after: datetime) -> datetime:
    try:
        return next_firing(
            after, plan.timezone, time.fromisoformat(plan.local_time), plan.recurrence == "weekdays"
        )
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValidationError("INVALID_TIMEZONE", "시간대를 확인해 주세요.") from exc


def schedule(
    plan: BriefingPlan, revision: int, wid: UUID, profile: MoldyProfile, stamp: str
) -> dict:
    hour, minute = map(int, plan.local_time.split(":"))
    day_range = "mon-fri" if plan.recurrence == "weekdays" else "*"
    return {
        "timezone": plan.timezone,
        "cron_expression": f"{minute} {hour} * * {day_range}",
        KEY: {
            "plan": plan.model_dump(mode="json"),
            "revision": revision,
            "work_id": str(wid),
            "generation": profile.main_generation,
            "profile": str(profile.id),
            "stamp": stamp,
        },
    }


def current_config(profile: MoldyProfile, trigger: AgentTrigger) -> dict | None:
    info = trigger.schedule_config.get(KEY)
    if (
        not isinstance(info, dict)
        or info.get("profile") != str(profile.id)
        or info.get("generation") != profile.main_generation
    ):
        return None
    return info


def _calendar_runs(ctx: OrgContext, trigger: AgentTrigger) -> Select[tuple[AgentTriggerRun]]:
    return (
        select(AgentTriggerRun)
        .where(
            trigger_runs_of_owner(trigger.id, ctx.user_id),
            AgentTriggerRun.tenant_id == ctx.tenant_id,
            AgentTriggerRun.agent_id == trigger.agent_id,
            AgentTriggerRun.source == "scheduled",
            AgentTriggerRun.input_message == "calendar.read",
        )
        .execution_options(populate_existing=True)
    )


async def list_briefings(
    db: AsyncSession, ctx: OrgContext, profile: MoldyProfile
) -> BriefingResponse:
    view = BriefingResponse()
    for row in await db.scalars(
        select(AgentTrigger)
        .where(personal_trigger_predicate(ctx), AgentTrigger.agent_id == profile.agent_id)
        .order_by(AgentTrigger.created_at.desc())
        .execution_options(populate_existing=True)
    ):
        info = current_config(profile, row)
        if not info:
            continue
        plan = BriefingPlan.model_validate(info["plan"])
        result = await db.scalar(
            _calendar_runs(ctx, row).order_by(AgentTriggerRun.created_at.desc()).limit(1)
        )
        active = row.status == "active"
        view.briefings.append(
            BriefingStatus(
                trigger_id=row.id,
                revision=info["revision"],
                plan=plan,
                active=active,
                next_at=next_at(plan, now_utc()).isoformat() if active else None,
                last_status=row.last_status,
                reason=result.reason_code
                if result
                and result.reason_code in ("reconnect", "reconfirm", "unavailable", "late")
                else None,
                result_ref=result.id if result else None,
                summary=result.output_preview if result and result.status == "success" else None,
            )
        )
    return view


async def require_calendar_policy(db: AsyncSession, ctx: OrgContext, profile: MoldyProfile) -> None:
    from app.exceptions import ForbiddenError
    from app.guardrails.policy import resolve_tool_risk
    from app.tools.keys import ToolRef, builtin_key
    from app.tools.risk import ToolRiskLevel

    risk = await resolve_tool_risk(db, ctx.tenant_id, "standard")
    ref = ToolRef(builtin_key("google_calendar_read"), "google_calendar_read")
    if risk is not None and (
        risk.tool_action(ref, ToolRiskLevel.READ_ONLY) != "allow"
        or risk.always_asks(ref)
        or risk.tool_asks(ref)
    ):
        raise ForbiddenError(
            "CALENDAR_APPROVAL_REQUIRED", "회사 정책에 따라 캘린더 자동 조회를 사용할 수 없어요."
        )
    await refuse_run(db, tenant_id=ctx.tenant_id, agent_id=profile.agent_id)


async def approval_stamp(
    db: AsyncSession,
    ctx: OrgContext,
    profile: MoldyProfile,
    plan: BriefingPlan,
    authz: AuthzService,
    *,
    approved: str | None = None,
) -> tuple[str, str, str]:
    await require_calendar_policy(db, ctx, profile)
    await require_agent_run(ctx, profile.agent_id, authz=authz)
    model = await _agent_model(db, ctx, profile)
    allowed = {choice.id for choice in await _models(db, ctx, authz)}
    if approved is None and model not in allowed:
        raise changed()
    agent = await _ensure_agent_fixed_for_trigger(db, profile.agent_id, ctx)
    credential = await account(db, ctx, plan.credential_id)
    policy = await current_web_ingress_policy(db, ctx.tenant_id)

    def stamp_for(model_id: UUID) -> str:
        return digest(
            [
                str(profile.id),
                profile.main_generation,
                profile.revision,
                str(model_id),
                agent.runtime_policy,
                policy.version,
                credential.connection_revision,
                plan.model_dump(mode="json"),
                "calendar.read",
            ]
        )

    if approved is not None:
        valid = any(stamp_for(candidate) == approved for candidate in allowed)
        return approved if valid else "", credential.name, credential.connection_revision
    return stamp_for(model), credential.name, credential.connection_revision


async def command(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService, data: BriefingRequest
) -> BriefingResponse:
    cid = data.conversation_id
    await resolve_main_target(db, ctx, cid, data.main)
    profile = await profile_for(db, ctx)
    if not profile or profile.main_conversation_id != data.main.main_conversation_id:
        raise conversation_not_found()
    await require_agent_run(ctx, profile.agent_id, authz=authz)
    if data.operation == "list":
        return await list_briefings(db, ctx, profile)
    from app.services.moldy_access_run import require_main_action

    if data.operation in ("calendars", "preview"):
        await require_main_action(db, ctx, "briefing")
    if data.operation == "calendars" and data.credential_id:
        await require_calendar_policy(db, ctx, profile)
        async with calendar_reader(db, ctx, data.credential_id) as client:
            options = await calendars(client)
        await resolve_main_target(db, ctx, cid, data.main)
        return BriefingResponse(
            calendars=[CalendarChoice(ref=k, label=v[1]) for k, v in options.items()]
        )
    from app.services.moldy_proposals import verify_action

    suggestion = None
    if data.operation == "preview":
        suggestion = await verify_action(
            db, ctx, cid, data.main, data.request_id, "briefing", plan=data.plan
        )
        if suggestion and data.trigger_id:
            raise changed()
    preview_stamp = None
    if data.operation == "preview" and data.plan:
        preview_stamp, _, expected = await approval_stamp(db, ctx, profile, data.plan, authz)
        async with calendar_reader(
            db, ctx, data.plan.credential_id, expected_revision=expected
        ) as client:
            if data.plan.calendar_ref not in await calendars(client):
                raise changed()
    proof = await acquire_execution_proof(db, ctx, root_agent_id=profile.agent_id)
    trigger = None
    revision = 1
    if data.trigger_id:
        trigger = await lock_row(
            db,
            proof.cursor,
            LockClass.TRIGGER,
            data.trigger_id,
            select(AgentTrigger)
            .where(
                personal_trigger_predicate(ctx),
                AgentTrigger.agent_id == profile.agent_id,
                AgentTrigger.id == data.trigger_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True),
        )
        if trigger is None:
            raise conversation_not_found()
    await acquire_execution_proof(db, ctx, conversation_ids=(cid,))
    await resolve_main_target(db, ctx, cid, data.main, lock=True)
    await require_agent_run(ctx, profile.agent_id, authz=authz)
    op = "briefing." + data.operation
    hashed = digest(data.model_dump(mode="json"))
    receipt = await db.scalar(
        select(MoldyRequest).where(
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.operation == op,
            MoldyRequest.request_id == data.request_id,
        )
    )
    if receipt:
        if receipt.request_hash != hashed:
            raise changed()
        if data.operation != "preview":
            return await list_briefings(db, ctx, profile)
    if data.operation in ("preview", "confirm"):
        await require_main_action(db, ctx, "briefing")
        suggestion = await verify_action(
            db, ctx, cid, data.main, data.request_id, "briefing", plan=data.plan
        )
        if suggestion and data.trigger_id:
            raise changed()
    now = now_utc()
    if trigger is not None:
        info = current_config(profile, trigger)
        if not info or info["revision"] != data.revision or not data.revision:
            raise changed()
        revision = data.revision + 1

    def remember(target: UUID) -> None:
        db.add(
            MoldyRequest(
                **owner(ctx),
                operation=op,
                request_id=data.request_id,
                request_hash=hashed,
                target_id=target,
                main_generation=profile.main_generation,
            )
        )

    if data.operation == "pause" and trigger:
        await retire_pending_read(db, ctx, trigger)
        pause_for_confirmation(trigger, trigger.schedule_config[KEY])
        remember(trigger.id)
        await db.commit()
        await sync_scheduler_for_trigger(db, trigger)
        return await list_briefings(db, ctx, profile)
    plan = data.plan
    stamp = ""
    label = ""
    if plan:
        stamp, label, _ = await approval_stamp(db, ctx, profile, plan, authz)
        if preview_stamp is not None and stamp != preview_stamp:
            raise changed()
    confirmation_id = receipt.target_id if receipt else data.confirmation_id
    if confirmation_id:
        linked = (
            await db.execute(
                select(MoldyConfirmation, MoldyStep, MoldyWork)
                .join_from(MoldyConfirmation, MoldyStep, MoldyStep.id == MoldyConfirmation.step_id)
                .join(MoldyWork, MoldyWork.id == MoldyStep.work_id)
                .where(
                    private_scope_predicate(MoldyConfirmation, ctx),
                    private_scope_predicate(MoldyStep, ctx),
                    private_scope_predicate(MoldyWork, ctx),
                    MoldyConfirmation.id == confirmation_id,
                    MoldyWork.conversation_id == profile.main_conversation_id,
                    MoldyWork.main_generation == profile.main_generation,
                    MoldyWork.operation == "briefing",
                    MoldyStep.step_key == "schedule",
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        if linked is None:
            raise conversation_not_found()
        approval, step, work = linked
        expires = approval.expires_at.replace(tzinfo=UTC)
        if expires <= now or approval.decision:
            raise changed()
        if data.operation == "reject":
            if approval.revision > 1:
                current = await db.scalar(
                    select(AgentTrigger)
                    .where(
                        personal_trigger_predicate(ctx),
                        AgentTrigger.agent_id == profile.agent_id,
                        AgentTrigger.id == approval.target_id,
                    )
                    .execution_options(populate_existing=True)
                )
                active = current_config(profile, current) if current else None
                if not active or active["revision"] != approval.revision - 1:
                    raise changed()
            approval.decision = "reject"
            approval.decided_at = now
            work.state = step.state = "cancelled"
            remember(approval.id)
            await db.commit()
            return await list_briefings(db, ctx, profile)
        if step.original_run_id != suggestion:
            raise changed()
        if not plan or step.target_version is None:
            raise changed()
        first = datetime.fromisoformat(step.target_version)
        if (
            approval.change_hash
            != digest(
                [
                    stamp,
                    str(data.trigger_id),
                    data.revision,
                    first.isoformat(),
                    data.main.model_dump(mode="json"),
                    str(cid),
                ]
            )
            or first <= now
        ):
            raise changed()
    else:
        if data.operation != "preview" or not plan:
            raise changed()
        first = next_at(plan, now)
        expires = min(now + timedelta(minutes=10), first)
        work = MoldyWork(
            **owner(ctx),
            conversation_id=profile.main_conversation_id,
            main_generation=profile.main_generation,
            execution_mode="schedule",
            operation="briefing",
            state="waiting",
        )
        db.add(work)
        await db.flush()
        step = MoldyStep(
            **owner(ctx),
            work_id=work.id,
            step_key="schedule",
            original_run_id=suggestion,
            state="waiting",
            args_ref=plan.credential_id,
            target_version=first.isoformat(),
            args_hash=stamp,
        )
        db.add(step)
        await db.flush()
        approval = MoldyConfirmation(
            **owner(ctx),
            step_id=step.id,
            revision=revision,
            target_id=data.trigger_id or uuid4(),
            change_hash=digest(
                [
                    stamp,
                    str(data.trigger_id),
                    data.revision,
                    first.isoformat(),
                    data.main.model_dump(mode="json"),
                    str(cid),
                ]
            ),
            expires_at=expires,
        )
        db.add(approval)
        await db.flush()
        remember(approval.id)
    if data.operation == "preview":
        view = BriefingResponse(
            confirmation_id=approval.id,
            account=label,
            next_at=first.isoformat(),
            following_at=next_at(plan, first).isoformat(),
            expires_at=expires.isoformat(),
        )
        await db.commit()
        return view
    if data.operation != "confirm":
        raise changed()
    if trigger is None:
        await _ensure_under_schedule_limit(db, ctx)
        trigger = AgentTrigger(
            **owner(ctx),
            id=approval.target_id,
            agent_id=profile.agent_id,
            name="개인 일정 브리핑",
            trigger_type="cron",
            input_message="calendar.read",
            conversation_policy="new_per_run",
            approval_policy="blocked",
            auto_pause_after_failures=1,
        )
        db.add(trigger)
    else:
        await retire_pending_read(db, ctx, trigger)
    trigger.timezone = plan.timezone
    trigger.schedule_config = schedule(plan, revision, work.id, profile, stamp)
    trigger.status = "active"
    approval.decision = "confirm"
    approval.decided_at = now
    work.state = step.state = "completed"
    step.source_ref = trigger.id
    remember(trigger.id)
    await db.commit()
    await sync_scheduler_for_trigger(db, trigger)
    return await list_briefings(db, ctx, profile)


async def _current_profile(
    db: AsyncSession, ctx: OrgContext, trigger: AgentTrigger, info: dict
) -> MoldyProfile | None:
    from app.feature_settings import MOLDY_MAIN, effective_setting

    if (await effective_setting(db, MOLDY_MAIN, ctx)).value is not True:
        return None
    profile = await profile_for(db, ctx)
    if (
        not profile
        or profile.agent_id != trigger.agent_id
        or current_config(profile, trigger) != info
        or not profile.main_conversation_id
    ):
        return None
    return profile


async def verified_work(
    db: AsyncSession, ctx: OrgContext, trigger: AgentTrigger, info: dict, plan: BriefingPlan
) -> tuple[MoldyWork, str | None, str]:
    from app.authz.runtime import runtime_authz

    profile = await _current_profile(db, ctx, trigger, info)
    if not profile:
        raise conversation_not_found()
    if (
        trigger.status != "active"
        or trigger.trigger_type != "cron"
        or trigger.input_message != "calendar.read"
        or trigger.conversation_policy != "new_per_run"
        or trigger.approval_policy != "blocked"
        or trigger.timezone != plan.timezone
        or trigger.target_conversation_id
        or trigger.schedule_conversation_id
    ):
        raise changed()
    stamp = info["stamp"]
    work = await db.scalar(
        select(MoldyWork)
        .join(MoldyStep, MoldyStep.work_id == MoldyWork.id)
        .join(MoldyConfirmation, MoldyConfirmation.step_id == MoldyStep.id)
        .where(
            private_scope_predicate(MoldyWork, ctx),
            private_scope_predicate(MoldyStep, ctx),
            private_scope_predicate(MoldyConfirmation, ctx),
            MoldyWork.id == UUID(info["work_id"]),
            MoldyWork.conversation_id == profile.main_conversation_id,
            MoldyWork.main_generation == profile.main_generation,
            MoldyWork.operation == "briefing",
            MoldyWork.execution_mode == "schedule",
            MoldyWork.state == "completed",
            MoldyStep.step_key == "schedule",
            MoldyStep.state == "completed",
            MoldyStep.args_ref == plan.credential_id,
            MoldyStep.source_ref == trigger.id,
            MoldyStep.args_hash == stamp,
            MoldyConfirmation.target_id == trigger.id,
            MoldyConfirmation.decision == "confirm",
            MoldyConfirmation.revision == info["revision"],
        )
    )
    if not work:
        raise changed()
    try:
        current, _, expected = await approval_stamp(
            db, ctx, profile, plan, runtime_authz(), approved=stamp
        )
    except AppError as exc:
        if exc.code not in {"CALENDAR_RECONNECT", "CREDENTIAL_NOT_FOUND"}:
            raise
        return work, "reconnect", ""
    return work, None if current == stamp else "reconfirm", expected


def pause_for_confirmation(trigger: AgentTrigger, info: dict) -> None:
    trigger.status = "paused"
    trigger.next_run_at = None
    trigger.schedule_config = {
        **trigger.schedule_config,
        KEY: {**info, "revision": info["revision"] + 1},
    }


def _firing_hash(trigger_id: UUID, revision: int, instant: datetime) -> str:
    return digest([trigger_id.hex, revision, instant.isoformat()])


@dataclass(frozen=True, slots=True)
class _PendingRead:
    run: AgentTriggerRun
    instant: datetime


async def _unfinished_read(
    db: AsyncSession, ctx: OrgContext, trigger: AgentTrigger, run_id: UUID
) -> _PendingRead | None:
    """Match the locked schedule to an unpublished read using both v1 receipt keys."""
    info = trigger.schedule_config[KEY]
    published = select(MoldyOutbox.id).where(
        private_scope_predicate(MoldyOutbox, ctx),
        MoldyOutbox.kind == "briefing",
        MoldyOutbox.source_ref == run_id,
    )
    found = await db.execute(
        _calendar_runs(ctx, trigger)
        .add_columns(MoldyRequest)
        .join(MoldyRequest, MoldyRequest.target_id == AgentTriggerRun.id)
        .where(
            AgentTriggerRun.id == run_id,
            AgentTriggerRun.status == "running",
            AgentTriggerRun.finished_at.is_(None),
            AgentTriggerRun.error_message.is_(None),
            AgentTriggerRun.reason_code.is_(None),
            AgentTriggerRun.conversation_id.is_(None),
            AgentTriggerRun.conversation_run_id.is_(None),
            AgentTriggerRun.output_preview.is_(None),
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.operation == "briefing.fire",
            MoldyRequest.main_generation == info["generation"],
            ~published.exists(),
        )
        .with_for_update(of=AgentTriggerRun)
        .limit(2)
    )
    rows = found.all()
    if len(rows) != 1:
        return None
    run, receipt = rows[0]
    accepted = receipt.created_at
    if accepted.tzinfo is None:
        accepted = accepted.replace(tzinfo=UTC)
    plan = BriefingPlan.model_validate(info["plan"])
    instant = next_at(plan, accepted.astimezone(UTC) - READ_WINDOW)
    if (
        instant > accepted
        or receipt.request_id != uuid5(trigger.id, instant.isoformat())
        or receipt.request_hash != _firing_hash(trigger.id, info["revision"], instant)
    ):
        return None
    return _PendingRead(run, instant)


def _discard_read(run: AgentTriggerRun) -> None:
    finished = datetime.now(UTC).replace(tzinfo=None)
    run.status = "skipped"
    run.reason_code = "briefing_changed"
    run.finished_at = finished
    run.duration_ms = max(0, int((finished - run.started_at).total_seconds() * 1000))


async def retire_pending_read(db: AsyncSession, ctx: OrgContext, trigger: AgentTrigger) -> None:
    """Close only the old run in the same transaction as the user's schedule change."""
    active = await find_in_flight_run(db, trigger.id)
    if active is not None and (pending := await _unfinished_read(db, ctx, trigger, active.id)):
        _discard_read(pending.run)


async def _expire_read(
    db: AsyncSession, trigger: AgentTrigger, run: AgentTriggerRun, blocked: str | None
) -> None:
    reason = blocked or "unavailable"
    pause_for_confirmation(trigger, trigger.schedule_config[KEY])
    await finish_trigger_run(
        db,
        trigger=trigger,
        run=run,
        conversation=None,
        status="failed",
        reason_code=reason,
        error_message=reason,
    )


async def fire(
    db: AsyncSession,
    ctx: OrgContext,
    trigger: AgentTrigger,
    clock: dict,
    *,
    force: bool,
    firing_id: UUID | None,
) -> AgentTriggerRun | None:
    from zoneinfo import ZoneInfo

    from app.authz.trigger_scope import require_trigger_actor
    from app.services.moldy_calendar import day_events
    from app.services.trigger_conversation_runtime import resolve_schedule_conversation

    info = trigger.schedule_config.get(KEY)
    if (
        not isinstance(info, dict)
        or trigger.status != "active"
        or force
        or clock.get("revision") != info["revision"]
        or clock.get("source") != "scheduled"
    ):
        return None
    plan = BriefingPlan.model_validate(info["plan"])
    instant = datetime.fromisoformat(clock["instant"]).astimezone(UTC)
    now = now_utc()
    if instant > now or next_at(plan, instant - timedelta(seconds=1)) != instant:
        return None
    occurrence = uuid5(trigger.id, instant.isoformat())
    request_hash = _firing_hash(trigger.id, info["revision"], instant)
    accepted = await db.scalar(
        select(MoldyRequest)
        .where(
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.operation == "briefing.fire",
            MoldyRequest.request_id == occurrence,
        )
        .execution_options(populate_existing=True)
    )
    if (
        firing_id is not None
        and (accepted is None or accepted.target_id != firing_id)
        and await db.scalar(select(AgentTriggerRun.id).where(AgentTriggerRun.id == firing_id))
    ):
        return None
    if accepted:
        if accepted.main_generation != info["generation"] or accepted.request_hash != request_hash:
            return None
        original = await db.scalar(
            _calendar_runs(ctx, trigger).where(AgentTriggerRun.id == accepted.target_id)
        )
        if original is None:
            return None
        if original.status != "running" or now - instant < READ_WINDOW:
            return original if await _current_profile(db, ctx, trigger, info) else None
        active = original
    else:
        active = await find_in_flight_run(db, trigger.id)
    if active is not None:
        pending = await _unfinished_read(db, ctx, trigger, active.id)
        if pending is None or now - pending.instant < READ_WINDOW:
            return None
        _, blocked, _ = await verified_work(db, ctx, trigger, info, plan)
        await _expire_read(db, trigger, pending.run, blocked)
        return pending.run if accepted else None
    work, blocked, expected = await verified_work(db, ctx, trigger, info, plan)
    run = await start_trigger_run(db, trigger, firing_id=firing_id)
    db.add(
        MoldyRequest(
            **owner(ctx),
            operation="briefing.fire",
            request_id=occurrence,
            request_hash=request_hash,
            target_id=run.id,
            main_generation=work.main_generation,
            created_at=now,
        )
    )
    if blocked:
        pause_for_confirmation(trigger, info)
        db.add(
            MoldyOutbox(
                **owner(ctx),
                work_id=work.id,
                source_ref=run.id,
                kind="briefing",
                revision=info["revision"],
            )
        )
        await finish_trigger_run(
            db,
            trigger=trigger,
            run=run,
            conversation=None,
            status="failed",
            reason_code=blocked,
            error_message=blocked,
        )
        return run
    if now - instant >= READ_WINDOW:
        await finish_trigger_run(
            db, trigger=trigger, run=run, conversation=None, status="skipped", reason_code="late"
        )
        return run
    trigger_id = trigger.id
    agent_id = trigger.agent_id
    run_id = run.id
    run.status = "running"
    await db.commit()
    outcome = "unavailable"
    summary = None
    zone = ZoneInfo(plan.timezone)
    try:
        async with calendar_reader(
            db, ctx, plan.credential_id, expected_revision=expected
        ) as client:
            options = await calendars(client)
            if plan.calendar_ref not in options:
                outcome = "reconnect"
            else:
                selected = options[plan.calendar_ref][0]
                calendar_day = await day_events(
                    client, selected, instant.astimezone(zone).date(), plan.timezone
                )
                outcome = calendar_day.status
                if outcome in {"empty", "partial", "ok"}:
                    slots = [
                        "종일" if event.all_day else event.start.astimezone(zone).strftime("%H:%M")
                        for event in calendar_day.entries
                    ]
                    summary = (
                        "오늘 일정 없음"
                        if outcome == "empty"
                        else ("일부 일정만 확인" if outcome == "partial" else "오늘 일정")
                        + f" {len(slots)}건 "
                        + ", ".join(slots[:20])
                    )
    except AppError as exc:
        if exc.code in {"CALENDAR_RECONNECT", "CREDENTIAL_NOT_FOUND"}:
            outcome = "reconnect"
    await db.rollback()
    proof = await acquire_execution_proof(db, ctx, root_agent_id=agent_id)
    locked = await lock_row(
        db,
        proof.cursor,
        LockClass.TRIGGER,
        trigger_id,
        select(AgentTrigger)
        .where(personal_trigger_predicate(ctx), AgentTrigger.id == trigger_id)
        .with_for_update()
        .execution_options(populate_existing=True),
    )
    if locked is None:
        return None
    if locked.schedule_config.get(KEY) != info:
        return await db.scalar(_calendar_runs(ctx, locked).where(AgentTriggerRun.id == run_id))
    pending = await _unfinished_read(db, ctx, locked, run_id)
    if pending is None or pending.instant != instant:
        return None
    run = pending.run
    try:
        await require_trigger_actor(db, locked)
        work, blocked, _ = await verified_work(db, ctx, locked, info, plan)
    except AppError:
        _discard_read(run)
        await db.commit()
        return run
    if now_utc() - instant >= READ_WINDOW:
        await _expire_read(db, locked, run, blocked)
        return run
    if blocked:
        summary = None
        outcome = blocked
    if not summary:
        pause_for_confirmation(locked, info)
    conversation = None
    if summary:
        conversation = await resolve_schedule_conversation(db, locked, ctx)
    db.add(
        MoldyOutbox(
            **owner(ctx),
            work_id=work.id,
            source_ref=run.id,
            kind="briefing",
            revision=info["revision"],
        )
    )
    await finish_trigger_run(
        db,
        trigger=locked,
        run=run,
        conversation=conversation,
        status="success" if summary else "failed",
        output_preview=summary,
        reason_code=outcome,
        error_message=None if summary else outcome,
    )
    return run
