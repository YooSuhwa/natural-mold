from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from time import monotonic_ns
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.sandbox_contract import SkillSandboxError
from app.agent_runtime.skill_builder.eval_cancellation import EvalRunCancelled
from app.agent_runtime.skill_evaluation_agent import run_trial
from app.agent_runtime.skill_executor import execute_evaluation_command
from app.authz.execution_access import utc
from app.authz.org_context import OrgContext
from app.cancel_deferred import finish_then_cancel
from app.exceptions import AppError
from app.models.skill_evaluation import SkillEvaluationTrial
from app.services.skill_evaluation_worker_types import SkillEvaluationContext

from . import agent_resources, evidence, paid
from .agent_caller import AgentCaller
from .agent_grade import grade_goal
from .agent_materials import AgentMaterials, TrialWorkspace, cleanup_workspace
from .agent_record import AgentRecord
from .rule_grader import grade_trial

_FAILED = frozenset({"unsafe", "step_limit", "trial_timeout", "tool_limit", "context_limit"})
_STOP = frozenset(
    {"cancelled", "evaluation_changed", "run_timeout", "provider_blocked", "provider_over_limit"}
)
_MEASUREMENTS = ("model_calls", "tokens_in", "tokens_out", "cost_usd")


@dataclass(frozen=True, slots=True)
class TrialOutcome:
    values: dict = field(repr=False)
    events: list[dict] = field(repr=False)
    stop_reason: str | None = None


def _incomplete(reason: str) -> dict:
    failed = reason in _FAILED
    return {
        "status": "failed" if failed else "unmeasured",
        "reason_code": reason,
        "passed": False if failed else None,
        "checks": None,
        "scores": None,
        "grade": None,
        "files": None,
        "record": None,
    }


@dataclass(slots=True, repr=False)
class _Trial:
    db: AsyncSession
    context: SkillEvaluationContext
    owner: OrgContext
    started_at: datetime
    deadline: float
    materials: AgentMaterials
    trial_id: UUID
    case_index: int
    repeat_index: int
    arm: str
    reserved: bool = False
    workspace: TrialWorkspace | None = None
    caller: AgentCaller | None = None
    command_count: int = 0
    work_ended_ns: int | None = None

    def expired(self) -> str | None:
        seconds = min(self.context.config["quote"]["timeout"], 3600)
        if evidence.now() >= utc(self.started_at) + timedelta(seconds=seconds):
            return "run_timeout"
        if asyncio.get_running_loop().time() >= self.deadline:
            return "trial_timeout"
        return None

    def check_time(self) -> None:
        if reason := self.expired():
            raise AppError(reason, "평가 시간이 끝났어요.", 409)

    async def prepare(self) -> None:
        self.check_time()
        self.reserved = await agent_resources.reserve_workspace(
            self.db, self.owner, self.context.run_id, self.trial_id
        )
        if not self.reserved:
            raise AppError("evaluation_changed", "실행 조건이 변경됐어요.", 409)
        self.check_time()
        self.workspace = await asyncio.to_thread(
            self.materials.open_trial,
            run_id=self.context.run_id,
            trial_id=self.trial_id,
            case_index=self.case_index,
            has_skill=self.arm == "with_skill",
        )

    async def close(self) -> bool:
        if not self.reserved:
            return True
        try:
            if self.db.in_transaction():
                await self.db.rollback()
            if self.workspace is not None:
                await asyncio.to_thread(self.workspace.close)
            else:
                await asyncio.to_thread(cleanup_workspace, self.context.run_id, self.trial_id)
            return await agent_resources.release_workspace(
                self.db, self.owner, self.context.run_id, self.trial_id
            )
        except (AppError, OSError, SQLAlchemyError):
            await self.db.rollback()
            return False

    def observe(self, event: dict) -> None:
        if event["started"]:
            self.command_count += 1

    async def run(self, case: dict) -> dict:
        await finish_then_cancel(self.prepare())
        self.check_time()
        workspace = self.workspace
        if workspace is None or workspace.has_skill != (self.arm == "with_skill"):
            return _incomplete("evaluation_changed")
        caller = self.caller = AgentCaller(
            self.db,
            self.context,
            started_at=self.started_at,
            deadline=self.deadline,
            workspace=workspace,
        )
        runtime = replace(
            self.context.runtime_context,
            audit_kind="skill_evaluation.agent",
            evaluation_observer=self.observe,
        )
        descriptor = runtime.descriptors[self.materials.slug]
        record = AgentRecord(str(self.trial_id), self.materials.slug, case["input"])

        async def authorize(argv: list[str]) -> None:
            self.check_time()
            await caller.authorize()
            self.check_time()

        hooks = agent_resources.sandbox_hooks(
            self.db, self.owner, self.context.run_id, self.trial_id, authorize
        )

        async def execute(argv: list[str]) -> dict:
            self.check_time()
            return await execute_evaluation_command(
                runtime, workspace, hooks, argv, audit_db=self.db
            )

        response = await run_trial(
            caller=caller,
            workspace=workspace,
            record=record,
            case_index=self.case_index,
            repeat_index=self.repeat_index,
            execute=execute if workspace.has_skill else None,
            skill_name=descriptor.name,
            description=descriptor.description,
        )
        self.work_ended_ns = monotonic_ns()
        reason = response.reason_code
        self.check_time()
        if reason in _STOP:
            return _incomplete(reason)
        grade = grade_reason = None
        if response.answer and paid.positive(case) and paid.has_goal(case):
            grade, grade_reason = await grade_goal(
                caller,
                case=case,
                answer=response.answer,
                case_index=self.case_index,
                repeat_index=self.repeat_index,
                arm=self.arm,
            )
            self.check_time()
            if grade_reason in _STOP:
                return _incomplete(grade_reason)
        result = await grade_trial(
            record=record,
            case=case,
            has_skill=workspace.has_skill,
            files=workspace.files(),
            grade=grade,
            secrets=caller.secrets,
            failure=reason if reason in _FAILED else None,
            interrupted=None if reason in _FAILED else reason or grade_reason,
        )
        result.pop("record_status")
        return result

    async def evaluate(self, case: dict) -> TrialOutcome:
        start = monotonic_ns()
        try:
            async with asyncio.timeout_at(self.deadline):
                values = await self.run(case)
        except EvalRunCancelled:
            values = _incomplete("cancelled")
        except TimeoutError:
            values = _incomplete(self.expired() or "trial_timeout")
        except SkillSandboxError:
            values = _incomplete("sandbox_error")
        except AppError as exc:
            reason = (
                exc.code
                if exc.code in _STOP | {"trial_timeout", "sandbox_error"}
                else "evaluation_changed"
            )
            values = _incomplete(reason)
        finally:
            end = self.work_ended_ns if self.work_ended_ns is not None else monotonic_ns()
            cleaned = await finish_then_cancel(self.close())
        if values["reason_code"] not in _STOP:
            if expired := self.expired():
                values = _incomplete(expired)
            elif not cleaned:
                values = _incomplete("sandbox_error")
        reason = values["reason_code"]
        caller = self.caller
        metrics = (
            caller.metrics()
            if caller is not None
            else {"tokens_in": 0, "tokens_out": 0, "model_calls": 0, "cost_usd": Decimal(0)}
        )
        values.update({name: metrics[name] for name in _MEASUREMENTS})
        values.update(
            command_count=self.command_count,
            duration_ms=(end - start) // 1_000_000,
        )
        stop = reason if reason in _STOP else None
        if not cleaned and stop is None:
            stop = "sandbox_error"
        return TrialOutcome(values, caller.events if caller is not None else [], stop)


async def evaluate_trial(
    db: AsyncSession,
    context: SkillEvaluationContext,
    *,
    started_at: datetime,
    deadline: float,
    materials: AgentMaterials,
    trial: SkillEvaluationTrial,
) -> TrialOutcome:
    owner = context.organization
    runtime = context.runtime_context
    descriptor = runtime.descriptors.get(materials.slug)
    slot = {"case_index": trial.case_index, "repeat_index": trial.repeat_index, "arm": trial.arm}
    if (
        not isinstance(owner, OrgContext)
        or trial.run_id != context.run_id
        or trial.status != "running"
        or slot not in context.config["quote"]["trials"]
        or trial.tenant_id != owner.tenant_id
        or trial.org_id != owner.org_id
        or trial.user_id != owner.user_id
        or runtime.tenant_id != owner.tenant_id
        or runtime.user_id != owner.user_id
        or runtime.run_id != str(context.run_id)
        or descriptor is None
        or descriptor.id != context.skill_id
        or descriptor.slug != materials.slug
        or trial.arm not in ("with_skill", "without_skill")
        or not 0 <= trial.case_index < len(context.evals)
    ):
        raise AppError("evaluation_changed", "실행 조건이 변경됐어요.", 409)
    case = context.evals[trial.case_index]
    if not isinstance(case, dict) or (trial.arm == "without_skill" and not paid.positive(case)):
        raise AppError("evaluation_changed", "평가 사례가 변경됐어요.", 409)
    attempt = _Trial(
        db,
        context,
        owner,
        started_at,
        deadline,
        materials,
        trial.id,
        trial.case_index,
        trial.repeat_index,
        trial.arm,
    )
    return await attempt.evaluate(case)
