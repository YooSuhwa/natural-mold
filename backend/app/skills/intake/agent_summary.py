from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from statistics import fmean
from uuid import UUID

from app.agent_runtime.skill_evaluation_tools import MAX_STEPS
from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.models.skill_evaluation import SkillEvaluationRun
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.schemas.skill_evaluation import SkillAgentEvaluationEstimateRequest
from app.schemas.skill_evaluation_result import JsonObject
from app.services.skill_evaluation_worker_types import SkillEvaluationContext, SkillEvaluationResult

from .agent_reasons import AGENT_REASONS
from .evaluation import summarize

type TrialKey = tuple[int, int, str]
type Vote = int | None


def _vote(trial: Trial | None) -> Vote:
    if trial is None:
        return None
    if trial.status == "failed":
        return 0
    if trial.status == "completed" and isinstance(trial.passed, bool):
        return int(trial.passed)
    return None


def _rate(values: list[Vote]) -> float | None:
    measured = [value for value in values if value is not None]
    return fmean(measured) if measured else None


def _counts(values: list[Vote]) -> JsonObject:
    return {
        "passed_count": values.count(1),
        "failed_count": values.count(0),
        "pass_rate": _rate(values),
    }


def _number(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _amount(value: object) -> Decimal | None:
    if not isinstance(value, str | Decimal):
        return None
    try:
        cost = Decimal(value)
        if cost.is_finite() and 0 <= cost < Decimal("1e12"):
            rounded = cost.quantize(Decimal("0.00000001"))
            if rounded == cost:
                return rounded
    except InvalidOperation:
        return None
    return None


@dataclass(frozen=True, slots=True)
class _Usage:
    calls: int | None
    incoming: int | None
    outgoing: int | None
    cost: Decimal | None

    @classmethod
    def event(cls, event: dict) -> _Usage:
        if event.get("unsent") is True:
            return cls(0, 0, 0, Decimal(0))
        measured = event.get("tokens_measured", True) is True
        return cls(
            1,
            _number(event.get("tokens_in")) if measured else None,
            _number(event.get("tokens_out")) if measured else None,
            _amount(event.get("cost_usd")),
        )

    @classmethod
    def saved(cls, trial: Trial) -> _Usage:
        return cls(
            _number(trial.model_calls),
            _number(trial.tokens_in),
            _number(trial.tokens_out),
            _amount(trial.cost_usd),
        )


def _usage(
    rows: dict[TrialKey, Trial],
    events: Sequence[dict],
    slots: set[str],
    *,
    retain_measured: bool = False,
) -> JsonObject | None:
    if not rows:
        return None
    calls: dict[TrialKey, dict[str, _Usage]] = defaultdict(dict)
    for event in events:
        slot = event.get("slot")
        if not isinstance(slot, str) or slot not in slots:
            continue
        parts = slot.split("/")
        if len(parts) != 5 or not parts[1].isdecimal() or not parts[2].isdecimal():
            continue
        purpose, case, repeat, arm, _ = parts
        key = (int(case), int(repeat), arm)
        if purpose not in ("agent", "grade") or key not in rows:
            continue
        usage = _Usage.event(event)
        previous = calls[key].setdefault(slot, usage)
        if usage != previous:
            calls[key][slot] = _Usage(1, None, None, None)

    values: list[_Usage] = []
    token_values: list[_Usage] = []
    for key, row in rows.items():
        observed = calls.get(key)
        if not observed or len(observed) < (row.model_calls or 0):
            saved = _Usage.saved(row)
            values.append(saved)
            token_values.append(saved)
            continue
        same_calls = retain_measured and row.model_calls == sum(
            v.calls or 0 for v in observed.values()
        )
        if (
            same_calls
            and row.cost_usd is not None
            and any(v.cost is None for v in observed.values())
        ):
            values.append(_Usage.saved(row))
        else:
            values.extend(observed.values())
        if (
            same_calls
            and row.tokens_in is not None
            and row.tokens_out is not None
            and any(v.incoming is None or v.outgoing is None for v in observed.values())
        ):
            token_values.append(_Usage.saved(row))
        else:
            token_values.extend(observed.values())
    complete = all(v.calls is not None for v in values)
    tokens = complete and all(
        v.incoming is not None and v.outgoing is not None for v in token_values
    )
    priced = complete and all(v.cost is not None for v in values)
    known_cost = sum((v.cost for v in values if v.cost is not None), Decimal(0))
    count = sum(v.calls or 0 for v in values)
    state = "complete" if count else "not_called"
    if not tokens or not priced:
        state = (
            "partial"
            if any(v.cost is not None for v in values)
            or any(v.incoming is not None for v in token_values)
            else "unknown"
        )
    result: JsonObject = {
        "measured": tokens and priced,
        "tokens_measured": tokens,
        "measurement_state": state,
        "model_calls": count if complete else None,
        "tokens_in": sum(v.incoming or 0 for v in token_values) if tokens else None,
        "tokens_out": sum(v.outgoing or 0 for v in token_values) if tokens else None,
        "known_cost_usd": float(known_cost) if any(v.cost is not None for v in values) else None,
        "cost_usd": float(known_cost) if priced else None,
        "exact_cost_usd": format(known_cost, ".8f") if priced else None,
    }

    if not complete and any(v.calls is not None for v in values):
        result["known_model_calls"] = count
    if not tokens:
        for field, amounts in (
            ("known_tokens_in", [v.incoming for v in token_values]),
            ("known_tokens_out", [v.outgoing for v in token_values]),
        ):
            if any(amount is not None for amount in amounts):
                result[field] = sum(amount or 0 for amount in amounts)
    return result


def usage_for_trials(trials: Sequence[Trial], events: Sequence[dict]) -> JsonObject:
    rows = {(trial.case_index, trial.repeat_index, trial.arm): trial for trial in trials}
    slots = {
        f"{purpose}/{case}/{repeat}/{arm}/{n}"
        for case, repeat, arm in rows
        for purpose, limit in (("agent", MAX_STEPS), ("grade", 2))
        for n in range(limit)
    }
    return _usage(rows, events, slots, retain_measured=True) or {}


def usage_for_trial(
    trial: Trial, events: Sequence[dict]
) -> tuple[int | None, int | None, int | None, Decimal | None]:
    usage = usage_for_trials([trial], events)
    return (
        _number(usage.get("model_calls")),
        _number(usage.get("tokens_in")),
        _number(usage.get("tokens_out")),
        _amount(usage.get("exact_cost_usd")),
    )


def _usable(quote: dict) -> bool:
    options = quote.get("options")
    if not isinstance(options, dict) or not {"repeats", "baseline_comparison"} <= options.keys():
        return False
    try:
        request = SkillAgentEvaluationEstimateRequest.model_validate(
            {**options, "kind": "agent", "version": 2}
        )
    except (AppError, ValueError, TypeError):
        return False
    indexes = request.case_indexes
    negative = quote.get("negative_indexes", [])
    trials = quote.get("trials")
    slots = quote.get("slots")
    if not (
        quote.get("kind") == "agent"
        and all(isinstance(quote.get(key), str) for key in ("model", "runner_version", "prompt"))
        and isinstance(negative, list)
        and len(negative) <= len(indexes)
        and all(type(i) is int and i in indexes for i in negative)
        and len(set(negative)) == len(negative)
        and isinstance(trials, list)
        and 1 <= len(trials) <= len(indexes) * request.repeats * 2
        and isinstance(slots, list)
        and len(slots) <= len(trials) * (MAX_STEPS + 2)
        and all(isinstance(slot, str) and len(slot) <= 64 for slot in slots)
    ):
        return False
    if not all(
        isinstance(item, dict)
        and type(item.get("case_index")) is int
        and item["case_index"] in indexes
        and type(item.get("repeat_index")) is int
        and 0 <= item["repeat_index"] < request.repeats
        and item.get("arm") in ("with_skill", "without_skill")
        for item in trials
    ):
        return False
    keys = {(item["case_index"], item["repeat_index"], item["arm"]) for item in trials}
    paired = {i for i, _, arm in keys if arm == "without_skill"}
    if "negative_indexes" in quote:
        paired = set(indexes) - set(negative)
    expected = {
        (i, n, arm)
        for i in indexes
        for n in range(request.repeats)
        for arm in ("with_skill", "without_skill")
        if arm == "with_skill" or (request.baseline_comparison and i in paired)
    }
    return len(keys) == len(trials) and keys == expected


def _summary_plan(config: object, reason_code: str | None) -> dict:
    quote = config.get("quote") if isinstance(config, dict) else None
    if isinstance(quote, dict) and _usable(quote):
        return quote
    if reason_code not in AGENT_REASONS:
        raise ValueError("evaluation_changed")
    return {}


def build_result(
    context: SkillEvaluationContext,
    trials: Sequence[Trial],
    events: Sequence[dict],
    *,
    reason_code: str | None = None,
) -> SkillEvaluationResult:
    ctx = context.organization
    if not isinstance(ctx, OrgContext):
        raise ValueError("permission_required")
    return _aggregate(
        _summary_plan(context.config, reason_code),
        context.run_id,
        ctx.user_id,
        ctx,
        trials,
        events,
        reason_code,
    )


def build_recovered_result(
    run: SkillEvaluationRun,
    trials: Sequence[Trial],
    *,
    reason_code: str,
    ctx: OrgContext | None = None,
    events: Sequence[dict] = (),
) -> SkillEvaluationResult:
    plan = _summary_plan(run.run_config, reason_code)
    return _aggregate(plan, run.id, run.user_id, ctx, trials, events, reason_code)


def _aggregate(
    plan: dict,
    run_id: UUID,
    user_id: UUID,
    ctx: OrgContext | None,
    trials: Sequence[Trial],
    events: Sequence[dict],
    reason_code: str | None,
) -> SkillEvaluationResult:
    tenant = str(ctx.tenant_id) if ctx else plan.get("tenant")
    org = str(ctx.org_id) if ctx else plan.get("org")
    rows = {
        (row.case_index, row.repeat_index, row.arm): row
        for row in trials
        if row.run_id == run_id
        and row.user_id == user_id
        and (ctx is None or row.user_id == ctx.user_id)
        and (tenant is None or str(row.tenant_id) == tenant)
        and (org is None or str(row.org_id) == org)
    }
    planned = {
        (item["case_index"], item["repeat_index"], item["arm"]) for item in plan.get("trials", [])
    }
    if planned:
        rows = {key: row for key, row in rows.items() if key in planned}
    else:
        planned = set(rows)
    options = plan.get("options", {})
    repeats = options.get("repeats") or 1 + max((key[1] for key in planned), default=0)
    indexes = sorted({key[0] for key in planned})
    compared = {index for index, _, arm in planned if arm == "without_skill"}
    negative = plan.get("negative_indexes")
    if negative is None and options.get("baseline_comparison") and plan.get("trials"):
        negative = set(indexes) - compared
    finished = {key: trial for key, trial in rows.items() if trial.status != "running"}
    started = {key[0] for key in finished}
    pairs = []
    cases: list[JsonObject] = []
    votes: list[Vote] = []
    comparison: list[Vote] = []
    for index in indexes:
        enabled = [_vote(finished.get((index, n, "with_skill"))) for n in range(repeats)]
        baseline = [_vote(finished.get((index, n, "without_skill"))) for n in range(repeats)]
        if index in compared:
            if plan:
                pairs.append((enabled, baseline))
            comparison.extend(baseline)
        votes.extend(enabled)
        if index in started:
            cases.append(
                {
                    "case_index": index,
                    "with_skill_pass_rate": _rate(enabled),
                    "without_skill_pass_rate": _rate(baseline),
                }
            )

    full = reason_code is None and len(finished) == len(planned)
    result = summarize(pairs, len(negative or ()), repeats, complete=full)
    benchmark: JsonObject = {
        key: result[key]
        for key in ("requested", "valid", "status", "with_rate", "without_rate", "lift")
        if key in result
    }
    benchmark["missing"] = result["requested"] - result["valid"]
    benchmark["negative_count"] = len(negative) if negative is not None else None
    summary: JsonObject = {"case_count": len(cases), **_counts(votes), "status": result["status"]}
    if comparison:
        summary["without_skill"] = _counts(comparison)
    if finished and all(row.duration_ms is not None for row in finished.values()):
        summary["duration_ms"] = sum(row.duration_ms or 0 for row in finished.values())
    if reason_code is not None:
        summary["reason_code"] = (
            reason_code if reason_code in AGENT_REASONS else "evaluation_interrupted"
        )
    elif finished and summary["pass_rate"] is None:
        summary["reason_code"] = next(
            (
                row.reason_code
                for _, row in sorted(finished.items())
                if row.arm == "with_skill" and row.reason_code in AGENT_REASONS
            ),
            "evidence_missing",
        )
    return SkillEvaluationResult(
        summary=summary,
        benchmark=benchmark,
        case_results=cases,
        usage=_usage(rows, events, set(plan.get("slots", []))),
        runner_model=plan.get("model"),
        runner_version=plan.get("runner_version", "moldy-agent-1"),
        grader_prompt_version=plan.get("prompt", "independent-5"),
        eval_schema_version=2,
    )
