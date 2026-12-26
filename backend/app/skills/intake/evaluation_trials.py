import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, Select, and_, delete, insert, literal, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.authz.skill_binding_scope import skill_child_parent
from app.models.skill import Skill
from app.models.skill_builder_session import utc_now_naive
from app.models.skill_evaluation import SkillEvaluationCleanup as Cleanup
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationSet as EvaluationSet
from app.models.skill_evaluation import SkillEvaluationTrial as Trial

RETENTION = timedelta(days=30)
TERMINAL = ("completed", "failed", "cancelled")


def utc_naive(at: datetime) -> datetime:
    return at.astimezone(UTC).replace(tzinfo=None) if at.tzinfo else at


def kind_matches(run: Run) -> bool:
    config = run.run_config if run.run_config is not None else {}
    if not isinstance(config, dict):
        return False
    quote = config.get("quote", {})
    if not isinstance(quote, dict):
        return False
    if run.kind == "answer":
        return quote.get("kind", "answer") == "answer"
    return run.kind == "agent" and config.get("v") == 2 and quote.get("kind") == "agent"


def payload_expired(run: Run, *, at: datetime | None = None) -> bool:
    if run.kind != "agent" and (run.run_config or {}).get("v") != 2:
        return False
    if (run.run_config or {}).get("payload_expired") is True:
        return True
    return (
        run.status in TERMINAL
        and run.completed_at is not None
        and utc_naive(run.completed_at) <= utc_naive(at or utc_now_naive()) - RETENTION
    )


_TRANSIENT = frozenset(
    {
        "candidates",
        "selections",
        "input",
        "inputs",
        "user_input",
        "expected",
        "answer",
        "answers",
        "response",
        "output",
        "outputs",
        "record",
        "files",
        "materials",
        "grader_feedback",
        "feedback",
        "instructions",
        "messages",
        "transcript",
        "proposal",
        "proposals",
        "details",
        "error_detail",
        "file_name",
        "path",
        "command",
        "arguments",
    }
)


def retained_payload(value: Any, *, metadata: bool = False) -> Any:
    if isinstance(value, list):
        return [
            retained_payload(item, metadata=metadata)
            for item in value
            if metadata or not isinstance(item, str)
        ]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if key == "grade" and not (metadata and isinstance(item, dict) and "provider" in item):
            continue
        if key in _TRANSIENT or key == "cases" and not isinstance(item, str):
            continue
        if key == "reason" and item not in ("missing_usage", "invalid_counts"):
            continue
        if (
            isinstance(item, str)
            and not metadata
            and key
            not in {
                "reason_code",
                "reason",
                "status",
                "measurement_state",
                "exact_cost_usd",
                "event_id",
                "attempt_id",
                "at",
                "slot",
                "comparison_digest",
                "grader_model",
            }
        ):
            continue
        result[key] = retained_payload(item, metadata=metadata)
    return result


def expired_results(run: Run) -> dict[str, Any]:
    values = {
        "summary": run.summary,
        "benchmark": run.benchmark,
        "usage": run.usage,
        "case_results": run.case_results,
        "estimate": run.estimate,
        "run_config": run.run_config,
    }
    config = run.run_config or {}
    if run.kind != "agent" and config.get("v") != 2:
        return values
    quote = config.get("quote")
    if (run.summary or {}).get("status") == "proposal":
        values["case_results"] = None
    if (
        run.kind == "agent"
        or run.grader_prompt_version == "independent-5"
        or isinstance(quote, dict)
        and quote.get("prompt") == "independent-5"
    ):
        values = {
            key: retained_payload(value, metadata=key in {"run_config", "estimate"})
            for key, value in values.items()
        }
        config = values["run_config"] or {}
    else:
        if isinstance(quote, dict):
            config = {**config, "quote": {k: v for k, v in quote.items() if k != "candidates"}}
        if values["case_results"]:
            values["case_results"] = [
                {k: v for k, v in row.items() if k != "selections"}
                for row in values["case_results"]
                if isinstance(row, dict)
            ]
    values["run_config"] = {**config, "payload_expired": True}
    return values


def owned_runs(ctx: OrgContext) -> Select[tuple[UUID]]:
    return (
        select(Run.id)
        .join(Skill, skill_child_parent(Run))
        .join(EvaluationSet, EvaluationSet.id == Run.evaluation_set_id)
        .where(
            private_scope_predicate(Skill, ctx),
            Skill.is_system.is_(False),
            skill_child_parent(EvaluationSet),
        )
        .correlate(None)
    )


def trial_scope(
    ctx: OrgContext,
    run_id: UUID | None,
    *,
    skill_id: UUID | None = None,
    set_id: UUID | None = None,
) -> ColumnElement[bool]:
    parent = owned_runs(ctx).where(Run.kind == "agent")
    if run_id is not None:
        parent = parent.where(Run.id == run_id)
    if skill_id is not None:
        parent = parent.where(Run.skill_id == skill_id)
    if set_id is not None:
        parent = parent.where(Run.evaluation_set_id == set_id)
    return and_(private_scope_predicate(Trial, ctx), Trial.run_id.in_(parent))


def trial_query(
    ctx: OrgContext,
    run_id: UUID | None,
    *,
    skill_id: UUID | None = None,
    set_id: UUID | None = None,
) -> Select[tuple[Trial]]:
    return select(Trial).where(trial_scope(ctx, run_id, skill_id=skill_id, set_id=set_id))


async def add_trial(
    db: AsyncSession,
    ctx: OrgContext,
    run_id: UUID,
    *,
    case_index: int,
    repeat_index: int,
    arm: str,
    trial_id: UUID | None = None,
) -> Trial | None:
    source = (
        owned_runs(ctx)
        .where(
            Run.id == run_id,
            Run.kind == "agent",
            Run.status == "running",
            Run.cancellation_requested_at.is_(None),
            Run.run_config["v"].as_integer() == 2,
            Run.run_config["quote"]["kind"].as_string() == "agent",
        )
        .with_for_update(of=Run)
        .add_columns(
            literal(trial_id or uuid4()),
            literal(ctx.tenant_id),
            literal(ctx.org_id),
            literal(ctx.user_id),
            literal(case_index),
            literal(repeat_index),
            literal(arm),
            literal("running"),
            literal(utc_now_naive()),
        )
    )
    return await db.scalar(
        insert(Trial)
        .from_select(
            [
                "run_id",
                "id",
                "tenant_id",
                "org_id",
                "user_id",
                "case_index",
                "repeat_index",
                "arm",
                "status",
                "created_at",
            ],
            source,
        )
        .returning(Trial)
    )


def _cleanup_scope(ctx: OrgContext, run_id: UUID) -> ColumnElement[bool]:
    return and_(
        private_scope_predicate(Cleanup, ctx),
        Cleanup.run_id == run_id,
        Cleanup.trial_id.in_(select(Trial.id).where(trial_scope(ctx, run_id))),
    )


def cleanup_query(ctx: OrgContext, run_id: UUID) -> Select[tuple[Cleanup]]:
    return (
        select(Cleanup)
        .where(_cleanup_scope(ctx, run_id))
        .order_by(Cleanup.created_at, Cleanup.resource_key)
    )


async def reserve_resource(
    db: AsyncSession,
    ctx: OrgContext,
    run_id: UUID,
    trial_id: UUID,
    *,
    resource_type: str,
    resource_key: UUID,
) -> bool:
    if resource_type not in {"workspace", "sandbox"}:
        return False
    locked = (
        owned_runs(ctx)
        .where(
            Run.id == run_id,
            Run.kind == "agent",
            Run.status == "running",
            Run.cancellation_requested_at.is_(None),
        )
        .with_for_update(of=Run)
    )
    if await db.scalar(locked) is None:
        return False
    source = select(
        Trial.id,
        Trial.run_id,
        Trial.tenant_id,
        Trial.org_id,
        Trial.user_id,
        literal(resource_key),
        literal(resource_type),
        literal(utc_now_naive()),
    ).where(trial_scope(ctx, run_id), Trial.id == trial_id, Trial.status == "running")
    registered = await db.scalar(
        insert(Cleanup)
        .from_select(
            [
                "trial_id",
                "run_id",
                "tenant_id",
                "org_id",
                "user_id",
                "resource_key",
                "resource_type",
                "created_at",
            ],
            source,
        )
        .returning(Cleanup.resource_key)
    )
    if registered is None:
        return False
    await db.execute(update(Run).where(Run.id == run_id).values(cleanup_pending=True))
    return True


async def bind_sandbox(
    db: AsyncSession, ctx: OrgContext, run_id: UUID, resource_key: UUID, sandbox_id: str
) -> bool:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", sandbox_id):
        return False
    updated = await db.scalar(
        update(Cleanup)
        .where(
            _cleanup_scope(ctx, run_id),
            Cleanup.resource_key == resource_key,
            Cleanup.resource_type == "sandbox",
            Cleanup.sandbox_id.is_(None),
        )
        .values(sandbox_id=sandbox_id)
        .returning(Cleanup.resource_key)
    )
    return updated is not None


async def release_resource(
    db: AsyncSession, ctx: OrgContext, run_id: UUID, resource_key: UUID
) -> bool:
    locked = owned_runs(ctx).where(Run.id == run_id, Run.kind == "agent").with_for_update(of=Run)
    if await db.scalar(locked) is None:
        return False
    deleted = await db.scalar(
        delete(Cleanup)
        .where(
            _cleanup_scope(ctx, run_id),
            Cleanup.resource_key == resource_key,
        )
        .returning(Cleanup.resource_key)
    )
    if deleted is None:
        return False
    pending = await db.scalar(select(cleanup_query(ctx, run_id).exists()))
    await db.execute(update(Run).where(Run.id == run_id).values(cleanup_pending=bool(pending)))
    return True
