from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.authz.org_context import OrgContext
from app.error_codes import skill_evaluation_run_not_found, skill_evaluation_trial_not_found
from app.guardrails.detectors import mask_secret_spans
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationSet as EvaluationSet
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.schemas.skill_evaluation import (
    EvaluationArm,
    RunResponse,
    SkillAgentEvaluationRunResponse,
    SkillEvaluationReason,
    SkillEvaluationRunResponse,
    SkillEvaluationSetResponse,
    SkillEvaluationTrialDetail,
    SkillEvaluationTrialSummary,
)
from app.services.skill_evaluation_service import latest_runs_by_evaluation_set
from app.skills.intake.agent_ledger import history_usage, trial_usage
from app.skills.intake.agent_reasons import AGENT_REASONS
from app.skills.intake.evaluation_trials import (
    RETENTION,
    TERMINAL,
    expired_results,
    payload_expired,
    retained_payload,
    trial_query,
    trial_scope,
    utc_naive,
)

_ARMS: tuple[EvaluationArm, ...] = ("with_skill", "without_skill")
_REASON_KEYS = frozenset(("reason", "grader_feedback", "eval_feedback", "feedback"))
_AGENT_LABELS = {
    "status": {
        "unavailable",
        "insufficient",
        "improved",
        "worse",
        "similar",
        "completed",
        "cancelled",
        "failed",
        "unmeasured",
    },
    "measurement_state": {"not_called", "complete", "partial", "unknown"},
    "reason": {"missing_usage", "invalid_counts"},
    "reason_code": AGENT_REASONS,
}


def _code(value: object) -> str | None:
    return value if isinstance(value, str) and value in AGENT_REASONS else None


def _public_metrics(value: Any) -> Any:
    if isinstance(value, list):
        return [_public_metrics(item) for item in value if not isinstance(item, str)]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if not isinstance(item, str):
            result[key] = _public_metrics(item)
        elif (
            item in _AGENT_LABELS.get(key, ())
            or key == "exact_cost_usd"
            and re.fullmatch(r"[0-9]{1,12}\.[0-9]{8}", item)
            or key == "comparison_digest"
            and re.fullmatch(r"[a-f0-9]{64}", item)
        ):
            result[key] = item
    return result


def _without_reasons(value: Any) -> Any:
    if isinstance(value, list):
        return [_without_reasons(item) for item in value]
    if isinstance(value, dict):
        return {
            k: v if k in ("input", "expected") else _without_reasons(v)
            for k, v in value.items()
            if k not in _REASON_KEYS
        }
    return value


def _reason(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return mask_secret_spans(redact_protocol_data("skill_evaluation", value.strip()))


def answer_reasons(run: Run) -> list[SkillEvaluationReason]:
    if run.kind != "answer":
        raise skill_evaluation_run_not_found()
    if payload_expired(run):
        return []
    results: list[SkillEvaluationReason] = []
    for index, row in enumerate(run.case_results or []):
        if not isinstance(row, dict):
            continue
        case_index = row.get("case_index", index)
        if type(case_index) is not int or case_index < 0:
            continue
        start = len(results)
        for arm in _ARMS:
            grades = row.get(arm)
            if not isinstance(grades, list):
                continue
            for repeat_index, grade in enumerate(grades):
                if not isinstance(grade, dict):
                    continue
                reason = _reason(grade.get("reason")) or _reason(grade.get("grader_feedback"))
                if reason:
                    results.append(
                        SkillEvaluationReason(
                            case_index=case_index, repeat_index=repeat_index, arm=arm, reason=reason
                        )
                    )
        legacy = _reason(row.get("grader_feedback"))
        if len(results) == start and legacy:
            results.append(
                SkillEvaluationReason(
                    case_index=case_index, repeat_index=0, arm="with_skill", reason=legacy
                )
            )
    return results


@dataclass(frozen=True)
class _Progress:
    completed: int = 0
    unmeasured: int = 0
    latest: datetime | None = None
    usage: dict | None = None


async def _progress(
    db: AsyncSession, context: OrgContext, runs: list[Run]
) -> dict[UUID, _Progress]:
    ids = [r.id for r in runs if r.kind == "agent"]
    if not ids:
        return {}
    rows = await db.execute(
        select(
            Trial.run_id,
            func.count().filter(Trial.status != "running"),
            func.count().filter(Trial.status == "unmeasured"),
            func.max(Trial.created_at),
            func.max(Trial.completed_at),
        )
        .where(Trial.run_id.in_(ids), trial_scope(context, None))
        .group_by(Trial.run_id)
    )
    usage = await history_usage(db, context, runs)
    return {
        key: _Progress(completed, unmeasured, max(created, ended or created), usage.get(key))
        for key, completed, unmeasured, created, ended in rows
    }


def _result_fields(run: Run) -> dict[str, Any]:
    data = {
        name: getattr(run, name)
        for name in SkillEvaluationRunResponse.model_fields
        if name != "reasons_expire_at"
    }
    payload = ("summary", "benchmark", "case_results", "usage")
    if run.kind == "agent":
        for key in payload:
            data[key] = _public_metrics(retained_payload(data[key]))
        return data
    if (run.run_config or {}).get("v") == 2 and run.status in TERMINAL and run.completed_at:
        data["reasons_expire_at"] = (utc_naive(run.completed_at) + RETENTION).replace(tzinfo=UTC)
    if payload_expired(run):
        retained = expired_results(run)
        for key in payload:
            data[key] = retained[key]
    for key in ("summary", "benchmark", "case_results"):
        data[key] = _without_reasons(data[key])
    return data


def _agent_view(run: Run, progress: _Progress) -> SkillAgentEvaluationRunResponse:
    fields = _result_fields(run)
    if progress.usage is not None:
        fields["usage"] = _public_metrics(progress.usage)
    config = run.run_config or {}
    quote = config.get("quote")
    quote = quote if isinstance(quote, dict) else {}
    options = quote.get("options")
    options = options if isinstance(options, dict) else {}
    estimate = run.estimate or {}
    return SkillAgentEvaluationRunResponse.model_validate(
        {
            **fields,
            "case_indexes": options.get("case_indexes", estimate.get("case_indexes", [])),
            "repeats": options.get("repeats", 1),
            "baseline_comparison": options.get("baseline_comparison", False),
            "max_trials": quote.get("max_trials", estimate.get("max_trials", 0)),
            "completed_trials": progress.completed,
            "unmeasured_trials": progress.unmeasured,
            "reason_code": None
            if run.status == "cancelled"
            else _code((run.summary or {}).get("reason_code")),
            "updated_at": max(run.updated_at, progress.latest or run.updated_at),
        }
    )


async def run_responses(
    db: AsyncSession, context: OrgContext, runs: list[Run]
) -> list[RunResponse]:
    counts = await _progress(db, context, runs)
    return [
        _agent_view(run, counts.get(run.id, _Progress()))
        if run.kind == "agent"
        else SkillEvaluationRunResponse.model_validate(_result_fields(run))
        for run in runs
    ]


async def run_response(db: AsyncSession, context: OrgContext, run: Run) -> RunResponse:
    return (await run_responses(db, context, [run]))[0]


async def visible_successors(
    db: AsyncSession, rows: list[EvaluationSet]
) -> dict[UUID, UUID | None]:
    resolved: dict[UUID, UUID | None] = {}
    if not rows:
        return resolved
    if not any((row.generation_strategy or {}).get("hidden") for row in rows):
        return {row.id: row.id for row in rows}
    links = {
        key: strategy or {}
        for key, strategy in await db.execute(
            select(EvaluationSet.id, EvaluationSet.generation_strategy).filter_by(
                user_id=rows[0].user_id, skill_id=rows[0].skill_id
            )
        )
    }
    for row in rows:
        key = row.id
        chain: set[UUID] = set()
        while key in links and key not in resolved and key not in chain:
            current = links[key]
            if not current.get("hidden"):
                resolved[key] = key
                break
            chain.add(key)
            successor = current.get("successor")
            if not isinstance(successor, str):
                break
            try:
                next_id = UUID(successor)
            except ValueError:
                break
            if links.get(next_id, {}).get("previous") != str(key):
                break
            key = next_id
        resolved.update(dict.fromkeys(chain, resolved.get(key)))
        resolved.setdefault(row.id, None)
    return resolved


def new_set_response(row: EvaluationSet) -> SkillEvaluationSetResponse:
    return SkillEvaluationSetResponse.model_validate(row).model_copy(
        update={"latest_visible_id": row.id}
    )


async def set_responses(
    db: AsyncSession, context: OrgContext, skill: Skill, rows: list[EvaluationSet]
) -> list[SkillEvaluationSetResponse]:
    ids = [row.id for row in rows]
    answers = await latest_runs_by_evaluation_set(
        db, skill=skill, user_id=context.user_id, evaluation_set_ids=ids
    )
    agents = await latest_runs_by_evaluation_set(
        db,
        skill=skill,
        user_id=context.user_id,
        evaluation_set_ids=ids,
        kind="agent",
        context=context,
    )
    progress = await _progress(db, context, list(agents.values()))
    successors = await visible_successors(db, rows)
    return [
        SkillEvaluationSetResponse.model_validate(row).model_copy(
            update={
                "latest_visible_id": successors[row.id],
                "latest_run": SkillEvaluationRunResponse.model_validate(
                    _result_fields(answers[row.id])
                )
                if row.id in answers
                else None,
                "latest_agent_run": _agent_view(
                    agents[row.id], progress.get(agents[row.id].id, _Progress())
                )
                if row.id in agents
                else None,
            }
        )
        for row in rows
    ]


def _trial_view(
    trial: Trial, usage: dict | None, *, expired: bool, has_record: bool
) -> SkillEvaluationTrialSummary:
    goal = (trial.scores or {}).get("goal_met")
    updates = {
        "reason_code": _code(trial.reason_code),
        "goal_met": goal if type(goal) is int and goal in (0, 1) else None,
        "record_status": "expired" if expired else "available" if has_record else "unavailable",
    }
    if usage is not None:
        updates.update(
            model_calls=usage["model_calls"],
            tokens_in=usage["tokens_in"],
            tokens_out=usage["tokens_out"],
            cost_usd=usage["exact_cost_usd"],
        )
    return SkillEvaluationTrialSummary.model_validate(trial).model_copy(update=updates)


def _trials(context: OrgContext, run: Run):
    if run.kind != "agent":
        raise skill_evaluation_run_not_found()
    return trial_query(context, run.id, skill_id=run.skill_id, set_id=run.evaluation_set_id)


def _without_payload(query):
    return query.options(
        defer(Trial.record, raiseload=True),
        defer(Trial.grade, raiseload=True),
        defer(Trial.files, raiseload=True),
    )


async def trial_summaries(
    db: AsyncSession, context: OrgContext, run: Run
) -> list[SkillEvaluationTrialSummary]:
    query = _without_payload(_trials(context, run)).add_columns(Trial.record.is_not(None))
    rows = (await db.execute(query.order_by(Trial.created_at, Trial.id).limit(30))).all()
    usage = await trial_usage(db, context, run, [trial for trial, _ in rows])
    expired = payload_expired(run)
    return [
        _trial_view(trial, usage.get(trial.id), expired=expired, has_record=has_record)
        for trial, has_record in rows
    ]


async def trial_detail(
    db: AsyncSession, context: OrgContext, run: Run, trial_id: UUID
) -> SkillEvaluationTrialDetail:
    query = _trials(context, run).where(Trial.id == trial_id)
    expired = payload_expired(run)
    if expired:
        query = _without_payload(query)
    row = await db.scalar(query)
    if not row:
        raise skill_evaluation_trial_not_found()
    usage = await trial_usage(db, context, run, [row])
    expired = expired or payload_expired(run)
    summary = _trial_view(
        row, usage.get(row.id), expired=expired, has_record=not expired and row.record is not None
    )
    return SkillEvaluationTrialDetail.model_validate(
        {
            **summary.model_dump(),
            "record": None if expired else row.record,
            "grade": None if expired else row.grade,
            "files": None if expired else row.files,
        }
    )
