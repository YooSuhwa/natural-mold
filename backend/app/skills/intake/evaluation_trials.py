from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, Select, and_, insert, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.authz.skill_binding_scope import skill_child_parent
from app.models.skill import Skill
from app.models.skill_builder_session import utc_now_naive
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationSet as EvaluationSet
from app.models.skill_evaluation import SkillEvaluationTrial as Trial

RETENTION = timedelta(days=30)
TERMINAL = ("completed", "failed", "cancelled")


def utc_naive(at: datetime) -> datetime:
    return at.astimezone(UTC).replace(tzinfo=None) if at.tzinfo else at


def payload_expired(run: Run, *, at: datetime | None = None) -> bool:
    if (run.run_config or {}).get("payload_expired") is True:
        return True
    return (
        run.status in TERMINAL
        and run.completed_at is not None
        and utc_naive(run.completed_at) <= utc_naive(at or utc_now_naive()) - RETENTION
    )


def owned_runs(ctx: OrgContext) -> Select[tuple[UUID]]:
    return (
        select(Run.id)
        .join(Skill, skill_child_parent(Run))
        .join(EvaluationSet, EvaluationSet.id == Run.evaluation_set_id)
        .where(
            private_scope_predicate(Skill, ctx),
            Skill.is_system.is_(False),
            Run.user_id == ctx.user_id,
            EvaluationSet.user_id == Run.user_id,
            EvaluationSet.skill_id == Run.skill_id,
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
