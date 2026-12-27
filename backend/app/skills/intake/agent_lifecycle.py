from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, load_only

from app.authz.execution_mode import bind_org
from app.authz.org_context import OrgContext
from app.database import tenant_session_from
from app.models.execution_contract import Participant
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.services.execution_contract.evaluation import finish_evaluation
from app.services.skill_evaluation_worker_outcomes import record_completed_audit
from app.services.skill_evaluation_worker_state import (
    mark_cancelled,
    mark_completed,
    mark_failed,
    mark_grading,
    record_run_audit,
)
from app.services.skill_evaluation_worker_tenants import _open_evaluations
from app.services.skill_evaluation_worker_types import SkillEvaluationContext

from . import agent_budget, agent_recovery, agent_summary, evidence
from .evaluation import same_json
from .evaluation_trials import add_trial, owned_runs, trial_query


class Stopped(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _revoked(config: dict) -> bool:
    return isinstance(config, dict) and any(
        config.get(key) is False for key in ("paid_consent", "external_consent", "command_consent")
    )


@dataclass(frozen=True, slots=True)
class AgentJob:
    context: SkillEvaluationContext
    owner: OrgContext
    started_at: datetime
    deadline: float

    @property
    def id(self) -> UUID:
        return self.context.run_id

    def remaining(self) -> float:
        return self.deadline - asyncio.get_running_loop().time()

    def require_time(self) -> None:
        if self.remaining() <= 0:
            raise Stopped("run_timeout")

    def _query(self):
        return select(Run).where(
            Run.id == self.id,
            Run.kind == "agent",
            Run.evaluation_set_id == self.context.evaluation_set_id,
            Run.skill_id == self.context.skill_id,
            Run.id.in_(owned_runs(self.owner)),
        )

    async def _lock(self, db: AsyncSession) -> Run:
        await bind_org(db, self.owner.tenant_id, self.owner.org_id)
        run = await db.scalar(
            self._query().with_for_update().execution_options(populate_existing=True)
        )
        if run is None:
            raise Stopped("evaluation_changed")
        return run

    def _check(self, run: Run, status: str) -> None:
        if (
            run.status == "cancelled"
            or run.cancellation_requested_at is not None
            or _revoked(run.run_config or {})
        ):
            raise Stopped("cancelled")
        quote = self.context.config["quote"]
        if (
            run.status != status
            or run.kind != "agent"
            or run.started_at != self.started_at
            or not same_json(run.run_config, self.context.config)
            or run.skill_version != self.context.skill_version
            or run.skill_content_hash != self.context.skill_content_hash
            or run.runner_version != quote["runner_version"]
            or run.runner_model != quote["model"]
            or run.grader_prompt_version != quote["prompt"]
            or run.eval_schema_version != 2
        ):
            raise Stopped("evaluation_changed")
        self.require_time()

    async def monitor(self, source: AsyncSession) -> None:
        async with tenant_session_from(source, self.owner) as db:
            await bind_org(db, self.owner.tenant_id, self.owner.org_id)
            run = await db.scalar(
                self._query().options(
                    load_only(
                        Run.status,
                        Run.kind,
                        Run.cancellation_requested_at,
                        Run.started_at,
                        Run.run_config,
                        Run.skill_version,
                        Run.skill_content_hash,
                        Run.runner_version,
                        Run.runner_model,
                        Run.grader_prompt_version,
                        Run.eval_schema_version,
                        raiseload=True,
                    )
                )
            )
            if run is None:
                raise Stopped("evaluation_changed")
            self._check(run, "running")

    async def begin_trial(self, db: AsyncSession, item: dict) -> Trial:
        self._check(await self._lock(db), "running")
        trial = await add_trial(
            db,
            self.owner,
            self.id,
            case_index=item["case_index"],
            repeat_index=item["repeat_index"],
            arm=item["arm"],
        )
        if trial is None:
            raise Stopped("evaluation_changed")
        self.require_time()
        await db.commit()
        return trial

    async def save_trial(self, db: AsyncSession, trial_id: UUID, values: dict) -> None:
        self._check(await self._lock(db), "running")
        trial = await db.scalar(
            trial_query(self.owner, self.id)
            .where(Trial.id == trial_id, Trial.status == "running")
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if trial is None:
            raise Stopped("evaluation_changed")
        trial.status = values["status"]
        trial.passed = values["passed"]
        trial.reason_code = values.get("reason_code")
        trial.scores = values.get("scores")
        trial.checks = values.get("checks")
        trial.grade = values.get("grade")
        trial.files = values.get("files")
        trial.record = values.get("record")
        trial.tokens_in = values.get("tokens_in")
        trial.tokens_out = values.get("tokens_out")
        trial.model_calls = values.get("model_calls")
        trial.command_count = values.get("command_count")
        trial.duration_ms = values.get("duration_ms")
        trial.cost_usd = values.get("cost_usd")
        trial.completed_at = evidence.now().astimezone(UTC).replace(tzinfo=None)
        await db.flush()
        self.require_time()
        await db.commit()

    async def _aggregate(self, db: AsyncSession, events: list[dict], reason: str | None):
        trials = list(
            await db.scalars(
                trial_query(self.owner, self.id)
                .options(
                    defer(Trial.record),
                    defer(Trial.files),
                    defer(Trial.grade),
                    defer(Trial.scores),
                    defer(Trial.checks),
                )
                .order_by(Trial.created_at, Trial.id)
                .execution_options(populate_existing=True)
            )
        )
        if reason and trials:
            ledger = await agent_budget.usage_for_run(db, self.owner, self.id, include_unsent=True)
            reconciled = {event["slot"] for event in ledger}
            events = [event for event in events if event.get("slot") not in reconciled] + ledger
        return agent_summary.build_result(self.context, trials, events, reason_code=reason)

    async def _close(self, db: AsyncSession, run: Run) -> Run:
        await db.flush()
        active = _open_evaluations().where(
            Participant.job_id == self.id,
            Participant.tenant_id == self.owner.tenant_id,
            Participant.org_id == self.owner.org_id,
            Participant.caller_user_id == self.owner.user_id,
        )
        if await db.scalar(active):
            await finish_evaluation(db, self.owner, self.id)
        await db.commit()
        return run

    async def complete(self, db: AsyncSession, events: list[dict]) -> Run:
        run = await self._lock(db)
        self._check(run, "running")
        if run.cleanup_pending:
            raise Stopped("sandbox_error")
        await mark_grading(db, run)
        await db.commit()
        run = await self._lock(db)
        self._check(run, "grading")
        result = await self._aggregate(db, events, None)
        self.require_time()
        if not await mark_completed(db, run, result):
            raise Stopped("cancelled")
        await record_completed_audit(db, run, result)
        return await self._close(db, run)

    async def interrupt(self, db: AsyncSession, events: list[dict], reason: str) -> Run:
        run = await self._lock(db)
        if run.status in ("completed", "failed"):
            return await self._close(db, run)
        cancelled = (
            run.status == "cancelled"
            or run.cancellation_requested_at is not None
            or _revoked(run.run_config or {})
            or reason == "cancelled"
        )
        if cancelled:
            reason = "cancelled"
        await agent_recovery.interrupt_running(db, self.owner, self.id, reason)
        await db.flush()
        result = await self._aggregate(db, events, reason)
        run.summary = result.summary
        run.benchmark = result.benchmark
        run.case_results = list(result.case_results)
        run.usage = result.usage
        if cancelled:
            if run.status != "cancelled":
                await mark_cancelled(db, run)
                await record_run_audit(db, run, "skill_evaluation.run_cancel")
        elif await mark_failed(db, run, reason):
            await record_run_audit(
                db,
                run,
                "skill_evaluation.run_fail",
                outcome="failure",
                metadata={"reason_code": reason},
            )
        return await self._close(db, run)
