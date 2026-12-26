from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.resource_scope import RequiredOrgScope
from app.models.skill_builder_session import JsonValue, utc_now_naive

if TYPE_CHECKING:
    from app.models.skill import Skill
    from app.models.user import User

SKILL_EVALUATION_RUN_STATUSES = (
    "queued",
    "running",
    "grading",
    "completed",
    "failed",
    "cancelled",
)

SKILL_EVALUATION_CASE_FEEDBACK_VERDICTS = ("agree", "disagree")


class SkillEvaluationSet(Base):
    __tablename__ = "skill_evaluation_sets"
    __table_args__ = (Index("ix_skill_evaluation_sets_skill_updated", "skill_id", "updated_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    skill_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("skills.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_kind: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
        default="builder",
        server_default="builder",
    )
    template_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    template_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    generation_strategy: Mapped[dict[str, JsonValue] | None] = mapped_column(
        JSON,
        nullable=True,
    )
    evals: Mapped[list[JsonValue]] = mapped_column(JSON, nullable=False)
    expectations_schema_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False),
        default=utc_now_naive,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False),
        default=utc_now_naive,
        onupdate=utc_now_naive,
        nullable=False,
    )

    user: Mapped[User] = relationship()
    skill: Mapped[Skill] = relationship()


class SkillEvaluationRun(Base):
    __tablename__ = "skill_evaluation_runs"
    __table_args__ = (
        Index("ix_skill_evaluation_runs_skill_created", "skill_id", "created_at"),
        Index("ix_skill_evaluation_runs_set_created", "evaluation_set_id", "created_at"),
        Index("ix_skill_evaluation_runs_status", "status"),
        Index("ix_skill_evaluation_runs_skill_kind_created", "skill_id", "kind", "created_at"),
        UniqueConstraint("id", "user_id", name="uq_skill_evaluation_runs_id_user"),
        CheckConstraint("kind IN ('answer', 'agent')", name="ck_skill_evaluation_runs_kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    skill_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("skills.id", ondelete="CASCADE"),
        nullable=False,
    )
    evaluation_set_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("skill_evaluation_sets.id", ondelete="CASCADE"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(16), default="answer", server_default="answer")
    cleanup_pending: Mapped[bool] = mapped_column(default=False, server_default="false")
    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="queued",
        server_default="queued",
    )
    skill_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    skill_content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    runner_model: Mapped[str | None] = mapped_column(String(160), nullable=True)
    runner_version: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
        default="1",
        server_default="1",
    )
    grader_prompt_version: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
        default="1",
        server_default="1",
    )
    eval_schema_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
    )
    run_config: Mapped[dict[str, JsonValue] | None] = mapped_column(JSON, nullable=True)
    estimate: Mapped[dict[str, JsonValue] | None] = mapped_column(JSON, nullable=True)
    summary: Mapped[dict[str, JsonValue] | None] = mapped_column(JSON, nullable=True)
    benchmark: Mapped[dict[str, JsonValue] | None] = mapped_column(JSON, nullable=True)
    usage: Mapped[dict[str, JsonValue] | None] = mapped_column(JSON, nullable=True)
    case_results: Mapped[list[JsonValue] | None] = mapped_column(JSON, nullable=True)
    artifact_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancellation_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=False),
        nullable=True,
    )
    cancellation_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False),
        default=utc_now_naive,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False),
        default=utc_now_naive,
        onupdate=utc_now_naive,
        nullable=False,
    )

    user: Mapped[User] = relationship()
    skill: Mapped[Skill] = relationship()
    evaluation_set: Mapped[SkillEvaluationSet] = relationship()


class SkillEvaluationTrial(RequiredOrgScope, Base):
    __tablename__ = "skill_evaluation_trials"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "user_id"],
            ["skill_evaluation_runs.id", "skill_evaluation_runs.user_id"],
            name="fk_skill_evaluation_trials_run",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "run_id", "case_index", "repeat_index", "arm", name="uq_skill_evaluation_trials_slot"
        ),
        UniqueConstraint(
            "id",
            "run_id",
            "tenant_id",
            "org_id",
            "user_id",
            name="uq_skill_evaluation_trials_scope",
        ),
        CheckConstraint("case_index BETWEEN 0 AND 49", name="ck_skill_evaluation_trial_case"),
        CheckConstraint("repeat_index BETWEEN 0 AND 2", name="ck_skill_evaluation_trial_repeat"),
        CheckConstraint(
            "arm IN ('with_skill', 'without_skill')", name="ck_skill_evaluation_trial_arm"
        ),
        CheckConstraint(
            "status IN ('running','completed','failed','unmeasured')",
            name="ck_skill_evaluation_trial_status",
        ),
        CheckConstraint(
            "tokens_in >= 0 AND tokens_out >= 0 AND model_calls >= 0 AND command_count >= 0 "
            "AND duration_ms >= 0 AND cost_usd >= 0",
            name="ck_skill_evaluation_trial_measurements",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID]
    case_index: Mapped[int]
    repeat_index: Mapped[int]
    arm: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="running")
    reason_code: Mapped[str | None] = mapped_column(String(40))
    passed: Mapped[bool | None]
    scores: Mapped[dict[str, JsonValue] | None] = mapped_column(JSON(none_as_null=True))
    checks: Mapped[list[dict[str, JsonValue]] | None] = mapped_column(JSON(none_as_null=True))
    grade: Mapped[dict[str, JsonValue] | None] = mapped_column(JSON(none_as_null=True))
    record: Mapped[dict[str, JsonValue] | None] = mapped_column(JSON(none_as_null=True))
    files: Mapped[list[dict[str, JsonValue]] | None] = mapped_column(JSON(none_as_null=True))
    tokens_in: Mapped[int | None]
    tokens_out: Mapped[int | None]
    model_calls: Mapped[int | None]
    command_count: Mapped[int | None]
    duration_ms: Mapped[int | None]
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 8))
    created_at: Mapped[datetime] = mapped_column(default=utc_now_naive)
    completed_at: Mapped[datetime | None]


class SkillEvaluationCleanup(RequiredOrgScope, Base):
    __tablename__ = "skill_evaluation_cleanups"
    __table_args__ = (
        ForeignKeyConstraint(
            ["trial_id", "run_id", "tenant_id", "org_id", "user_id"],
            [
                "skill_evaluation_trials.id",
                "skill_evaluation_trials.run_id",
                "skill_evaluation_trials.tenant_id",
                "skill_evaluation_trials.org_id",
                "skill_evaluation_trials.user_id",
            ],
            name="fk_skill_evaluation_cleanups_trial",
            ondelete="RESTRICT",
        ),
        Index("ix_skill_evaluation_cleanups_run_created", "run_id", "created_at"),
        CheckConstraint(
            "resource_type IN ('workspace', 'sandbox') "
            "AND (resource_type = 'sandbox' OR sandbox_id IS NULL)",
            name="ck_skill_evaluation_cleanup_resource",
        ),
    )

    resource_key: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    run_id: Mapped[uuid.UUID]
    trial_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID]
    resource_type: Mapped[str] = mapped_column(String(16))
    sandbox_id: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(default=utc_now_naive)


class SkillEvaluationCaseFeedback(Base):
    """Per-case human verdict on a grader result — display-only in v1 (D2)."""

    __tablename__ = "skill_evaluation_case_feedbacks"
    __table_args__ = (
        UniqueConstraint(
            "run_id",
            "user_id",
            "case_index",
            name="uq_skill_eval_case_feedback_run_user_case",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("skill_evaluation_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    case_index: Mapped[int] = mapped_column(Integer, nullable=False)
    verdict: Mapped[str] = mapped_column(String(10), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False),
        default=utc_now_naive,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False),
        default=utc_now_naive,
        onupdate=utc_now_naive,
        nullable=False,
    )

    run: Mapped[SkillEvaluationRun] = relationship()
