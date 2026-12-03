"""Persist Room requests, assignment attempts, durable execution and usage attribution."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_activation import app_role
from app.migrations.org_authz_v1.rls_policies import TablePolicy, create_policy_sql, enable_sql

revision = "i72_room_work"
down_revision = "i71_room_member_confirmation"
branch_labels = None
depends_on = None


_TABLES = (
    "room_messages",
    "room_requests",
    "room_router_calls",
    "room_tasks",
    "room_execution_bindings",
    "room_assignments",
    "room_deliveries",
    "room_work_commands",
    "room_assignment_runs",
    "room_question_waits",
)


def _room_scope(table: str) -> list[sa.SchemaItem]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id"],
            ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
            name=f"fk_{table}_room_scope",
            ondelete="CASCADE",
        ),
    ]


def _timestamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _create_room_messages() -> None:
    op.create_table(
        "room_messages",
        *_room_scope("room_messages"),
        sa.Column("thread_id", sa.Uuid(), nullable=False),
        sa.Column("author_user_id", sa.Uuid(), nullable=False),
        sa.Column("member_period_id", sa.Uuid()),
        sa.Column("client_request_id", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("target_agent_ids", sa.JSON(), server_default="[]", nullable=False),
        sa.Column("body_digest", sa.String(64)),
        sa.Column("policy_version", sa.String(64)),
        sa.Column("policy_semantic_digest", sa.String(64)),
        sa.Column("detector_version", sa.String(128)),
        _timestamp("updated_at"),
        _timestamp("created_at"),
        sa.CheckConstraint(
            "policy_semantic_digest IS NULL OR length(policy_semantic_digest) = 64",
            name="ck_room_message_policy_semantics",
        ),
        sa.UniqueConstraint("id", "room_id", "author_user_id", name="uq_room_message_actor"),
        sa.UniqueConstraint("id", "room_id", name="uq_room_messages_room"),
        sa.UniqueConstraint(
            "room_id", "author_user_id", "client_request_id", name="uq_room_message_key"
        ),
    )
    op.create_index(
        "ix_room_message_thread",
        "room_messages",
        ["room_id", "thread_id", "created_at", "id"],
        unique=False,
    )


def _create_room_requests() -> None:
    op.create_table(
        "room_requests",
        *_room_scope("room_requests"),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("requester_user_id", sa.Uuid(), nullable=False),
        sa.Column("member_period_id", sa.Uuid(), nullable=False),
        sa.Column("auto_run_streak", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "initial_input_consumed", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column("run_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "retained_priced_usd",
            sa.Numeric(precision=24, scale=6),
            server_default="0",
            nullable=False,
        ),
        sa.Column("retained_tokens", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("retained_unpriced_count", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("retained_pending_count", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("max_assignments", sa.Integer()),
        sa.Column("max_runs", sa.Integer()),
        sa.Column("max_concurrent", sa.Integer()),
        sa.Column("max_auto_streak", sa.Integer()),
        sa.Column("max_cost_usd", sa.Numeric(18, 8)),
        sa.Column("deadline_at", sa.DateTime(timezone=True)),
        _timestamp("updated_at"),
        _timestamp("created_at"),
        sa.CheckConstraint(
            "auto_run_streak >= 0 AND run_count >= 0 AND (max_assignments IS NULL OR "
            "max_assignments >= 0) AND (max_runs IS NULL OR max_runs >= 0) AND "
            "(max_concurrent IS NULL OR max_concurrent >= 0) AND (max_auto_streak IS NULL "
            "OR max_auto_streak >= 0) AND (max_cost_usd IS NULL OR max_cost_usd >= 0)",
            name="ck_room_request_limits",
        ),
        sa.CheckConstraint(
            "retained_priced_usd >= 0 AND retained_tokens >= 0 AND retained_unpriced_count "
            ">= 0 AND retained_pending_count >= 0",
            name="ck_room_request_retained",
        ),
        sa.ForeignKeyConstraint(
            ["message_id", "room_id", "requester_user_id"],
            ["room_messages.id", "room_messages.room_id", "room_messages.author_user_id"],
            name="fk_room_request_message",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("id", "requester_user_id", name="uq_room_request_requester"),
        sa.UniqueConstraint("id", "room_id", name="uq_room_request_room"),
        sa.UniqueConstraint("message_id", name="uq_room_request_message"),
    )
    op.create_index(
        "ix_room_request_requester",
        "room_requests",
        ["room_id", "requester_user_id", "created_at"],
        unique=False,
    )


def _create_room_router_calls() -> None:
    op.create_table(
        "room_router_calls",
        *_room_scope("room_router_calls"),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("requester_user_id", sa.Uuid(), nullable=False),
        sa.Column("model_id", sa.Uuid(), nullable=False),
        sa.Column("model_name", sa.String(100), nullable=False),
        sa.Column("credential_scope", sa.String(20)),
        sa.Column("input_rate", sa.Numeric(precision=12, scale=8)),
        sa.Column("output_rate", sa.Numeric(precision=12, scale=8)),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        _timestamp("created_at"),
        sa.CheckConstraint(
            "credential_scope IS NULL OR credential_scope IN ('personal','tenant')",
            name="ck_room_router_credential_scope",
        ),
        sa.CheckConstraint(
            "status IN ('pending','unmeasured','settled')", name="ck_room_router_status"
        ),
        sa.CheckConstraint(
            "(input_rate IS NULL OR input_rate >= 0) AND (output_rate IS NULL OR output_rate >= 0)",
            name="ck_room_router_rates",
        ),
        sa.ForeignKeyConstraint(
            ["request_id", "requester_user_id"],
            ["room_requests.id", "room_requests.requester_user_id"],
            name="fk_room_router_call_requester",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["request_id", "room_id"],
            ["room_requests.id", "room_requests.room_id"],
            name="fk_room_router_call_request",
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_room_router_call_request",
        "room_router_calls",
        ["room_id", "request_id", "status"],
        unique=False,
    )


def _create_room_tasks() -> None:
    op.create_table(
        "room_tasks",
        *_room_scope("room_tasks"),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("initial_room_agent_id", sa.Uuid()),
        _timestamp("updated_at"),
        _timestamp("created_at"),
        sa.ForeignKeyConstraint(
            ["request_id", "room_id"],
            ["room_requests.id", "room_requests.room_id"],
            name="fk_room_task_request",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("id", "room_id", "request_id", name="uq_room_task_request"),
        sa.UniqueConstraint("request_id", "initial_room_agent_id", name="uq_room_task_target"),
    )


def _create_room_execution_bindings() -> None:
    op.create_table(
        "room_execution_bindings",
        *_room_scope("room_execution_bindings"),
        sa.Column("room_agent_id", sa.Uuid(), nullable=False),
        sa.Column("agent_id", sa.Uuid(), nullable=False),
        sa.Column("requester_user_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_source", sa.String(20), server_default="room", nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        _timestamp("created_at"),
        sa.CheckConstraint("conversation_source = 'room'", name="ck_room_binding_source"),
        sa.CheckConstraint("generation >= 1", name="ck_room_binding_generation"),
        sa.ForeignKeyConstraint(
            ["conversation_id", "org_id", "tenant_id", "requester_user_id", "conversation_source"],
            [
                "conversations.id",
                "conversations.org_id",
                "conversations.tenant_id",
                "conversations.user_id",
                "conversations.source",
            ],
            name="fk_room_binding_hidden_conversation",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["request_id", "requester_user_id"],
            ["room_requests.id", "room_requests.requester_user_id"],
            name="fk_room_binding_requester",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["task_id", "room_id", "request_id"],
            ["room_tasks.id", "room_tasks.room_id", "room_tasks.request_id"],
            name="fk_room_binding_task",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("conversation_id", name="uq_room_binding_conversation"),
        sa.UniqueConstraint("id", "conversation_id", name="uq_room_binding_id_conversation"),
        sa.UniqueConstraint(
            "id",
            "room_id",
            "request_id",
            "task_id",
            "room_agent_id",
            "agent_id",
            name="uq_room_binding_task_agent",
        ),
        sa.UniqueConstraint("task_id", "generation", name="uq_room_binding_generation"),
    )


def _create_room_assignments() -> None:
    op.create_table(
        "room_assignments",
        *_room_scope("room_assignments"),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("room_work_generation", sa.Integer(), server_default="0", nullable=False),
        sa.Column("room_agent_id", sa.Uuid(), nullable=False),
        sa.Column("agent_id", sa.Uuid(), nullable=False),
        sa.Column("identity_mode", sa.String(16), nullable=False),
        sa.Column("credential_subject_user_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("is_current", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("binding_id", sa.Uuid()),
        sa.Column("status", sa.String(24), server_default="queued", nullable=False),
        sa.Column("wait_reason", sa.String(40)),
        sa.Column("hold_reason", sa.String(40)),
        sa.Column("outcome", sa.String(64)),
        _timestamp("queued_at"),
        sa.Column("queue_priority", sa.Integer(), server_default="0", nullable=False),
        sa.Column("policy_version", sa.Integer()),
        sa.Column("policy_hash", sa.String(64)),
        sa.Column(
            "force_new_conversation", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        _timestamp("updated_at"),
        _timestamp("created_at"),
        sa.CheckConstraint(
            "identity_mode IN ('fixed','per_user')", name="ck_room_assignment_identity"
        ),
        sa.CheckConstraint("status != 'running' OR is_current", name="ck_room_assignment_active"),
        sa.CheckConstraint(
            "status IN ('queued','running','waiting','completed','failed','canceled','rejected')",
            name="ck_room_assignment_status",
        ),
        sa.CheckConstraint("attempt_no >= 1", name="ck_room_assignment_attempt"),
        sa.CheckConstraint("room_work_generation >= 0", name="ck_room_assignment_generation"),
        sa.ForeignKeyConstraint(
            ["binding_id", "room_id", "request_id", "task_id", "room_agent_id", "agent_id"],
            [
                "room_execution_bindings.id",
                "room_execution_bindings.room_id",
                "room_execution_bindings.request_id",
                "room_execution_bindings.task_id",
                "room_execution_bindings.room_agent_id",
                "room_execution_bindings.agent_id",
            ],
            name="fk_room_assignment_binding_scope",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["binding_id"],
            ["room_execution_bindings.id"],
            name="fk_room_assignment_binding",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["task_id", "room_id", "request_id"],
            ["room_tasks.id", "room_tasks.room_id", "room_tasks.request_id"],
            name="fk_room_assignment_task",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("id", "org_id", "tenant_id", name="uq_room_assignment_scope"),
        sa.UniqueConstraint(
            "id",
            "room_id",
            "request_id",
            "task_id",
            "binding_id",
            name="uq_room_assignment_binding",
        ),
        sa.UniqueConstraint(
            "id", "room_id", "request_id", "task_id", name="uq_room_assignment_task"
        ),
        sa.UniqueConstraint("id", "room_id", "request_id", name="uq_room_assignment_request"),
        sa.UniqueConstraint("task_id", "attempt_no", name="uq_room_assignment_attempt"),
    )
    op.create_index(
        "ix_room_assignment_lifecycle",
        "room_assignments",
        ["id"],
        unique=False,
        postgresql_where=sa.text(
            "is_current AND (status IN ('queued','running','waiting') OR "
            "hold_reason = 'stop_cleanup')"
        ),
        sqlite_where=sa.text(
            "is_current AND (status IN ('queued','running','waiting') OR "
            "hold_reason = 'stop_cleanup')"
        ),
    )
    op.create_index(
        "ix_room_assignment_queue",
        "room_assignments",
        ["room_id", "agent_id", "status", sa.text("queue_priority DESC"), "queued_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_room_assignment_sweep", "room_assignments", ["org_id", "status", "id"], unique=False
    )
    op.create_index(
        "uq_room_assignment_current",
        "room_assignments",
        ["task_id"],
        unique=True,
        postgresql_where=sa.text("is_current"),
        sqlite_where=sa.text("is_current"),
    )
    op.create_index(
        "uq_room_assignment_slot",
        "room_assignments",
        ["room_id", "agent_id"],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
        sqlite_where=sa.text("status = 'running'"),
    )


def _create_room_deliveries() -> None:
    op.create_table(
        "room_deliveries",
        *_room_scope("room_deliveries"),
        sa.Column("assignment_id", sa.Uuid(), nullable=False),
        sa.Column("delivery_key", sa.String(200), nullable=False),
        sa.Column("input_digest", sa.String(64)),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("binding_id", sa.Uuid()),
        sa.Column("conversation_id", sa.Uuid()),
        sa.Column("input_id", sa.Uuid()),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        _timestamp("updated_at"),
        _timestamp("created_at"),
        sa.CheckConstraint(
            "(status = 'accepted' AND input_id IS NOT NULL AND binding_id IS NOT NULL AND "
            "conversation_id IS NOT NULL) OR (status IN ('pending','failed','canceled') "
            "AND input_id IS NULL AND binding_id IS NULL AND conversation_id IS NULL)",
            name="ck_room_delivery_acceptance",
        ),
        sa.CheckConstraint(
            "input_digest IS NULL OR length(input_digest) = 64", name="ck_room_delivery_digest"
        ),
        sa.CheckConstraint("length(delivery_key) > 0", name="ck_room_delivery_key"),
        sa.ForeignKeyConstraint(
            ["assignment_id", "room_id", "request_id", "task_id", "binding_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
                "room_assignments.binding_id",
            ],
            name="fk_room_deliveries_bound_assignment",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["assignment_id", "room_id", "request_id", "task_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
            ],
            name="fk_room_deliveries_assignment",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["binding_id", "conversation_id"],
            ["room_execution_bindings.id", "room_execution_bindings.conversation_id"],
            name="fk_room_deliveries_conversation",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["input_id", "conversation_id", "delivery_key"],
            [
                "conversation_run_inputs.id",
                "conversation_run_inputs.conversation_id",
                "conversation_run_inputs.delivery_key",
            ],
            name="fk_room_delivery_input",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "assignment_id", "binding_id", "input_id", name="uq_room_delivery_assignment_input"
        ),
        sa.UniqueConstraint("input_id", name="uq_room_delivery_input"),
        sa.UniqueConstraint("room_id", "delivery_key", name="uq_room_delivery_key"),
    )
    op.create_index(
        "ix_room_delivery_pending", "room_deliveries", ["status", "created_at", "id"], unique=False
    )


def _create_room_work_commands() -> None:
    op.create_table(
        "room_work_commands",
        *_room_scope("room_work_commands"),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("client_request_id", sa.Uuid(), nullable=False),
        sa.Column("expected_assignment_id", sa.Uuid()),
        sa.Column("target_agent_id", sa.Uuid()),
        sa.Column("result_assignment_id", sa.Uuid()),
        sa.Column("operation", sa.String(24), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        _timestamp("next_check_at"),
        _timestamp("created_at"),
        sa.CheckConstraint(
            "operation IN "
            "('cancel','retry','reassign','confirm_proposal','reject_proposal','confirm_retry','confirm_failure')",
            name="ck_room_work_command_operation",
        ),
        sa.CheckConstraint(
            "status IN "
            "('applied','proposed','accepted','rejected','stopping','superseded','result_unknown','held','ready')",
            name="ck_room_work_command_status",
        ),
        sa.ForeignKeyConstraint(
            ["expected_assignment_id", "room_id", "request_id", "task_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
            ],
            name="fk_room_work_command_attempt",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["result_assignment_id", "room_id", "request_id", "task_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
            ],
            name="fk_room_work_command_result",
            ondelete="CASCADE",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["task_id", "room_id", "request_id"],
            ["room_tasks.id", "room_tasks.room_id", "room_tasks.request_id"],
            name="fk_room_work_command_task",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("result_assignment_id", name="uq_room_work_command_result"),
        sa.UniqueConstraint(
            "room_id", "actor_user_id", "client_request_id", name="uq_room_work_command_key"
        ),
    )
    op.create_index(
        "ix_room_work_command_recovery",
        "room_work_commands",
        ["next_check_at", "id"],
        unique=False,
        sqlite_where=sa.text("status IN ('stopping','held','ready')"),
        postgresql_where=sa.text("status IN ('stopping','held','ready')"),
    )
    op.create_index(
        "ix_room_work_command_task", "room_work_commands", ["task_id", "status"], unique=False
    )


def _create_room_assignment_runs() -> None:
    op.create_table(
        "room_assignment_runs",
        *_room_scope("room_assignment_runs"),
        sa.Column("assignment_id", sa.Uuid(), nullable=False),
        sa.Column("binding_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("request_run_number", sa.Integer(), nullable=False),
        sa.Column("turn_kind", sa.String(16), server_default="requester", nullable=False),
        sa.Column("parent_run_id", sa.Uuid()),
        sa.Column("input_id", sa.Uuid(), nullable=False),
        sa.Column(
            "delivery_input_id",
            sa.Uuid(),
            sa.Computed(
                "CASE WHEN parent_run_id IS NULL THEN input_id ELSE NULL END", persisted=True
            ),
        ),
        sa.Column("stop_code", sa.String(32)),
        sa.Column("observed_status", sa.String(20)),
        sa.Column("unmeasured_aux_calls", sa.Integer(), server_default="0", nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        _timestamp("created_at"),
        sa.CheckConstraint(
            "observed_status IS NULL OR observed_status IN "
            "('completed','failed','interrupted','canceled','stale')",
            name="ck_room_run_observed_status",
        ),
        sa.CheckConstraint(
            "stop_code IS NULL OR stop_code = 'quota_exceeded'", name="ck_room_run_stop_code"
        ),
        sa.CheckConstraint("unmeasured_aux_calls >= 0", name="ck_room_run_unmeasured_calls"),
        sa.CheckConstraint(
            "turn_kind IN ('requester','automatic','continuation','resume')",
            name="ck_room_run_turn_kind",
        ),
        sa.CheckConstraint(
            "parent_run_id IS NULL OR run_id <> parent_run_id", name="ck_room_run_parent"
        ),
        sa.CheckConstraint("request_run_number >= 1", name="ck_room_request_run_number"),
        sa.ForeignKeyConstraint(
            ["assignment_id", "binding_id", "delivery_input_id"],
            [
                "room_deliveries.assignment_id",
                "room_deliveries.binding_id",
                "room_deliveries.input_id",
            ],
            name="fk_room_assignment_run_delivery",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["assignment_id", "parent_run_id", "conversation_id"],
            [
                "room_assignment_runs.assignment_id",
                "room_assignment_runs.run_id",
                "room_assignment_runs.conversation_id",
            ],
            name="fk_room_assignment_resume_predecessor",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["assignment_id", "room_id", "request_id", "task_id", "binding_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
                "room_assignments.binding_id",
            ],
            name="fk_room_assignment_runs_bound_assignment",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["binding_id", "conversation_id"],
            ["room_execution_bindings.id", "room_execution_bindings.conversation_id"],
            name="fk_room_assignment_runs_conversation",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["input_id", "conversation_id", "run_id"],
            [
                "conversation_run_inputs.id",
                "conversation_run_inputs.conversation_id",
                "conversation_run_inputs.run_id",
            ],
            name="fk_room_assignment_run_input",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "conversation_id", "parent_run_id"],
            [
                "conversation_runs.id",
                "conversation_runs.conversation_id",
                "conversation_runs.parent_run_id",
            ],
            name="fk_room_assignment_resume_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "conversation_id"],
            ["conversation_runs.id", "conversation_runs.conversation_id"],
            name="fk_room_assignment_run_conversation",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "tenant_id", "org_id"],
            ["conversation_runs.id", "conversation_runs.tenant_id", "conversation_runs.org_id"],
            name="fk_room_assignment_run_scope",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "assignment_id", "run_id", "conversation_id", name="uq_room_assignment_run_approval"
        ),
        sa.UniqueConstraint("input_id", name="uq_room_assignment_run_input"),
        sa.UniqueConstraint("request_id", "request_run_number", name="uq_room_request_run_number"),
        sa.UniqueConstraint("run_id", name="uq_room_assignment_run"),
    )
    op.create_index(
        "ix_room_assignment_runs_attempt",
        "room_assignment_runs",
        ["assignment_id", "request_run_number"],
        unique=False,
    )


def _create_room_question_waits() -> None:
    op.create_table(
        "room_question_waits",
        *_room_scope("room_question_waits"),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("assignment_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("interrupt_id", sa.String(200), nullable=False),
        sa.Column("target_user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("answer_encrypted", sa.Text()),
        sa.Column("resumed_run_id", sa.Uuid()),
        _timestamp("updated_at"),
        _timestamp("created_at"),
        sa.CheckConstraint(
            "(status = 'pending' AND decided_at IS NULL AND answer_encrypted IS NULL AND "
            "resumed_run_id IS NULL) OR (status = 'answered' AND decided_at IS NOT NULL "
            "AND answer_encrypted IS NOT NULL AND resumed_run_id IS NULL) OR (status = "
            "'resumed' AND decided_at IS NOT NULL AND answer_encrypted IS NULL AND "
            "resumed_run_id IS NOT NULL AND resumed_run_id <> run_id) OR (status IN "
            "('expired', 'canceled') AND answer_encrypted IS NULL AND resumed_run_id IS "
            "NULL)",
            name="ck_room_question_waits_state",
        ),
        sa.CheckConstraint(
            "kind IN ('question', 'connection')", name="ck_room_question_waits_kind"
        ),
        sa.CheckConstraint("length(interrupt_id) > 0", name="ck_room_question_waits_interrupt"),
        sa.ForeignKeyConstraint(
            ["assignment_id", "resumed_run_id", "conversation_id"],
            [
                "room_assignment_runs.assignment_id",
                "room_assignment_runs.run_id",
                "room_assignment_runs.conversation_id",
            ],
            name="fk_room_question_waits_resumed_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["assignment_id", "room_id", "request_id", "task_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
            ],
            name="fk_room_question_waits_assignment",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["assignment_id", "run_id", "conversation_id"],
            [
                "room_assignment_runs.assignment_id",
                "room_assignment_runs.run_id",
                "room_assignment_runs.conversation_id",
            ],
            name="fk_room_question_waits_paused_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["request_id", "target_user_id"],
            ["room_requests.id", "room_requests.requester_user_id"],
            name="fk_room_question_waits_requester",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("run_id", "interrupt_id", name="uq_room_question_waits_interrupt"),
    )
    op.create_index(
        "ix_room_question_waits_assignment",
        "room_question_waits",
        ["assignment_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_room_question_waits_due", "room_question_waits", ["status", "expires_at"], unique=False
    )


def upgrade() -> None:
    _prepare_existing_tables()
    _create_room_messages()
    _create_room_requests()
    _create_room_router_calls()
    _create_room_tasks()
    _create_room_execution_bindings()
    _create_room_assignments()
    _create_room_deliveries()
    _create_room_work_commands()
    _create_room_assignment_runs()
    _create_room_question_waits()
    _link_existing_tables()
    _install_execution_guards()
    if op.get_bind().dialect.name == "postgresql":
        _install_work_policies()


_EXECUTION_REFERENCE_INDEXES = (
    (
        "conversations",
        "uq_room_conversation_identity",
        ["id", "org_id", "tenant_id", "user_id", "source"],
    ),
    ("conversation_runs", "uq_room_run_conversation", ["id", "conversation_id"]),
    ("conversation_runs", "uq_room_run_parent", ["id", "conversation_id", "parent_run_id"]),
    ("conversation_run_inputs", "uq_room_input_run", ["id", "conversation_id", "run_id"]),
    (
        "conversation_run_inputs",
        "uq_room_input_delivery",
        ["id", "conversation_id", "delivery_key"],
    ),
)
_I71_APPROVAL_SOURCES = "'chat','trigger','api','subagent','workflow','registration'"


def _prepare_existing_tables() -> None:
    for table, name, columns in _EXECUTION_REFERENCE_INDEXES:
        op.create_index(name, table, columns, unique=True)
    with op.batch_alter_table("rooms") as batch:
        batch.add_column(
            sa.Column("work_generation", sa.Integer(), nullable=False, server_default="0")
        )
        batch.create_check_constraint("ck_rooms_work_generation", "work_generation >= 0")
        batch.add_column(sa.Column("spend_cap_usd", sa.Numeric(18, 8)))
        batch.create_check_constraint(
            "ck_rooms_spend_cap", "spend_cap_usd IS NULL OR spend_cap_usd >= 0"
        )


def _link_existing_tables() -> None:
    with op.batch_alter_table("approval_requests") as batch:
        batch.add_column(sa.Column("room_assignment_id", sa.Uuid()))
        batch.add_column(sa.Column("room_resume_encrypted", sa.Text()))
        batch.drop_constraint("ck_approval_requests_source", type_="check")
        batch.create_check_constraint(
            "ck_approval_requests_source", f"source IN ({_I71_APPROVAL_SOURCES},'room')"
        )
        batch.create_check_constraint(
            "ck_approval_request_room_shape",
            "(room_assignment_id IS NULL AND source != 'room' AND room_resume_encrypted IS NULL)"
            " OR (room_assignment_id IS NOT NULL AND kind = 'tool' AND source = 'room'"
            " AND org_id IS NOT NULL AND trigger_id IS NULL AND trigger_run_id IS NULL"
            " AND api_run_id IS NULL AND workflow_run_id IS NULL AND workflow_step_run_id IS NULL"
            " AND resource_type IS NULL AND resource_id IS NULL)",
        )
        batch.create_foreign_key(
            "fk_approval_room_assignment_run",
            "room_assignment_runs",
            ["room_assignment_id", "run_id", "conversation_id"],
            ["assignment_id", "run_id", "conversation_id"],
            ondelete="CASCADE",
        )
        batch.create_foreign_key(
            "fk_approval_room_scope",
            "room_assignments",
            ["room_assignment_id", "org_id", "tenant_id"],
            ["id", "org_id", "tenant_id"],
            ondelete="CASCADE",
        )
        batch.create_foreign_key(
            "fk_approval_room_resumed_run",
            "room_assignment_runs",
            ["room_assignment_id", "resumed_run_id", "conversation_id"],
            ["assignment_id", "run_id", "conversation_id"],
            deferrable=True,
            initially="DEFERRED",
        )
        batch.create_index("ix_approval_room_assignment", ["room_assignment_id"])
    with op.batch_alter_table("token_usages") as batch:
        batch.add_column(sa.Column("room_id", sa.Uuid()))
        batch.add_column(sa.Column("room_request_id", sa.Uuid()))
        batch.add_column(sa.Column("room_assignment_id", sa.Uuid()))
        batch.create_check_constraint(
            "ck_token_usage_room_shape",
            "(room_id IS NULL AND room_request_id IS NULL AND room_assignment_id IS NULL) "
            "OR (room_id IS NOT NULL AND room_request_id IS NOT NULL AND org_id IS NOT NULL "
            "AND tenant_id IS NOT NULL)",
        )
        batch.create_foreign_key(
            "fk_token_usage_room_scope",
            "rooms",
            ["room_id", "org_id", "tenant_id"],
            ["id", "org_id", "tenant_id"],
            deferrable=True,
            initially="DEFERRED",
        )
        batch.create_foreign_key(
            "fk_token_usage_room_request",
            "room_requests",
            ["room_request_id", "room_id"],
            ["id", "room_id"],
            deferrable=True,
            initially="DEFERRED",
        )
        batch.create_foreign_key(
            "fk_token_usage_room_assignment",
            "room_assignments",
            ["room_assignment_id", "room_id", "room_request_id"],
            ["id", "room_id", "request_id"],
            deferrable=True,
            initially="DEFERRED",
        )
        batch.create_foreign_key(
            "fk_token_usage_room_run",
            "room_assignment_runs",
            ["room_assignment_id", "run_id", "conversation_id"],
            ["assignment_id", "run_id", "conversation_id"],
            deferrable=True,
            initially="DEFERRED",
        )
        batch.create_foreign_key(
            "fk_token_usage_room_aux",
            "room_assignment_runs",
            ["room_assignment_id", "auxiliary_run_id", "conversation_id"],
            ["assignment_id", "run_id", "conversation_id"],
            deferrable=True,
            initially="DEFERRED",
        )
        batch.create_foreign_key(
            "fk_token_usage_room_caller",
            "room_requests",
            ["room_request_id", "caller_user_id"],
            ["id", "requester_user_id"],
            deferrable=True,
            initially="DEFERRED",
        )
        batch.create_check_constraint(
            "ck_token_usage_room_physical",
            "room_assignment_id IS NULL OR (conversation_id IS NOT NULL AND "
            "((run_id IS NULL AND auxiliary_run_id IS NOT NULL) OR "
            "(run_id IS NOT NULL AND auxiliary_run_id IS NULL)))",
        )
        batch.create_index("ix_token_usage_room_request", ["room_id", "room_request_id"])
        batch.create_index("ix_token_usage_room_assignment", ["room_assignment_id"])


_IMMUTABLE = ("room_execution_bindings", "room_assignment_runs")


def _install_execution_guards() -> None:
    # Keep the original live agent pair at admission; both references are
    # snapshots afterwards so a later agent purge cannot rewrite history.
    db = op.get_bind()
    active_agent = (
        "SELECT 1 FROM room_agents a JOIN conversations c ON c.agent_id = a.agent_id "
        "WHERE a.id = NEW.room_agent_id AND a.room_id = NEW.room_id "
        "AND a.agent_id = NEW.agent_id AND c.id = NEW.conversation_id"
    )
    if db.dialect.name == "postgresql":
        schema = db.dialect.identifier_preparer.quote_identifier(
            db.execute(sa.text("SELECT current_schema()")).scalar_one()
        )
        op.execute(
            f"""
            CREATE FUNCTION moldy_check_room_binding_agent() RETURNS trigger
            LANGUAGE plpgsql SECURITY INVOKER
            SET search_path = pg_catalog, {schema}, pg_temp AS $fn$
            BEGIN
                IF NOT EXISTS ({active_agent} FOR SHARE OF a, c) THEN
                    RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = TG_NAME,
                        MESSAGE = 'Hidden conversation must use the invited Room agent';
                END IF;
                RETURN NEW;
            END
            $fn$
            """
        )
        op.execute(
            "CREATE TRIGGER ck_room_binding_live_agent BEFORE INSERT ON room_execution_bindings "
            "FOR EACH ROW EXECUTE FUNCTION moldy_check_room_binding_agent()"
        )
        op.execute(
            """
            CREATE FUNCTION moldy_immutable_room_execution() RETURNS trigger
            LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
            BEGIN
                RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = TG_NAME,
                    MESSAGE = 'Room execution identity is immutable';
            END
            $fn$
            """
        )
    elif db.dialect.name == "sqlite":
        op.execute(
            "CREATE TRIGGER ck_room_binding_live_agent BEFORE INSERT ON room_execution_bindings "
            f"FOR EACH ROW WHEN NOT EXISTS ({active_agent}) BEGIN "
            "SELECT RAISE(ABORT, 'Room binding requires the invited agent'); END"
        )
    for table in _IMMUTABLE:
        # PostgreSQL computes generated columns after BEFORE triggers, so compare
        # the stored identity inputs. Terminal observation and quota stop each latch once.
        columns = [
            c["name"]
            for c in sa.inspect(db).get_columns(table)
            if not c.get("computed")
            and c["name"] not in {"stop_code", "observed_status", "unmeasured_aux_calls"}
        ]
        changed = " OR ".join(f"OLD.{name} IS DISTINCT FROM NEW.{name}" for name in columns)
        if table == "room_assignment_runs":
            changed += (
                " OR (OLD.stop_code IS DISTINCT FROM NEW.stop_code AND "
                "(OLD.stop_code IS NOT NULL OR NEW.stop_code IS DISTINCT FROM 'quota_exceeded'))"
            )
            changed += (
                " OR (OLD.observed_status IS NOT NULL AND "
                "NEW.observed_status IS DISTINCT FROM OLD.observed_status)"
            )
            changed += " OR NEW.unmeasured_aux_calls < OLD.unmeasured_aux_calls"
        trigger = f"CREATE TRIGGER ck_{table}_immutable BEFORE UPDATE ON {table} FOR EACH ROW "
        if db.dialect.name == "postgresql":
            op.execute(
                trigger + f"WHEN ({changed}) EXECUTE FUNCTION moldy_immutable_room_execution()"
            )
        elif db.dialect.name == "sqlite":
            op.execute(
                trigger + f"WHEN {changed} BEGIN "
                "SELECT RAISE(ABORT, 'Room execution identity is immutable'); END"
            )


def _install_work_policies() -> None:
    db = op.get_bind()
    quote = db.dialect.identifier_preparer.quote
    role = app_role(db)
    tenant = "nullif(current_setting('app.tenant_id', true), '')::uuid"
    match = (
        "(current_setting('app.scope', true) = 'platform') "
        f"OR ({tenant} IS NOT NULL AND tenant_id = {tenant})"
    )
    for table in _TABLES:
        for statement in create_policy_sql(quote, TablePolicy(table, match, match)):
            op.execute(sa.text(statement))
        if role:
            op.execute(
                sa.text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {quote(table)} TO {quote(role)}")
            )
    if settings.db_rls_enabled:
        for statement in enable_sql(quote, _TABLES):
            op.execute(sa.text(statement))


def _require_unused_work_schema() -> None:
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        # Downgrading cannot drop another tenant's history or race a newly admitted request.
        op.execute("SET LOCAL row_security = off")
        tables = ", ".join((*_TABLES, "rooms", "token_usages", "approval_requests"))
        op.execute(sa.text(f"LOCK TABLE {tables} IN ACCESS EXCLUSIVE MODE"))
    checks = [f"EXISTS (SELECT 1 FROM {table})" for table in _TABLES]  # noqa: S608 - frozen names
    checks.extend(
        (
            "EXISTS (SELECT 1 FROM rooms WHERE spend_cap_usd IS NOT NULL OR work_generation <> 0)",
            "EXISTS (SELECT 1 FROM approval_requests WHERE room_assignment_id IS NOT NULL "
            "OR room_resume_encrypted IS NOT NULL OR source = 'room')",
            "EXISTS (SELECT 1 FROM token_usages WHERE room_id IS NOT NULL "
            "OR room_request_id IS NOT NULL OR room_assignment_id IS NOT NULL)",
        )
    )
    if db.scalar(sa.text("SELECT " + " OR ".join(checks))):
        raise RuntimeError(
            "Archive Room work, lifecycle and spending settings before downgrading i72_room_work"
        )


def downgrade() -> None:
    _require_unused_work_schema()
    with op.batch_alter_table("token_usages") as batch:
        batch.drop_index("ix_token_usage_room_assignment")
        batch.drop_index("ix_token_usage_room_request")
        batch.drop_constraint("fk_token_usage_room_caller", type_="foreignkey")
        batch.drop_constraint("fk_token_usage_room_aux", type_="foreignkey")
        batch.drop_constraint("fk_token_usage_room_run", type_="foreignkey")
        batch.drop_constraint("fk_token_usage_room_assignment", type_="foreignkey")
        batch.drop_constraint("fk_token_usage_room_request", type_="foreignkey")
        batch.drop_constraint("fk_token_usage_room_scope", type_="foreignkey")
        batch.drop_constraint("ck_token_usage_room_shape", type_="check")
        batch.drop_constraint("ck_token_usage_room_physical", type_="check")
        batch.drop_column("room_assignment_id")
        batch.drop_column("room_request_id")
        batch.drop_column("room_id")
    with op.batch_alter_table("approval_requests") as batch:
        batch.drop_index("ix_approval_room_assignment")
        batch.drop_constraint("fk_approval_room_resumed_run", type_="foreignkey")
        batch.drop_constraint("fk_approval_room_scope", type_="foreignkey")
        batch.drop_constraint("fk_approval_room_assignment_run", type_="foreignkey")
        batch.drop_constraint("ck_approval_request_room_shape", type_="check")
        batch.drop_constraint("ck_approval_requests_source", type_="check")
        batch.create_check_constraint(
            "ck_approval_requests_source", f"source IN ({_I71_APPROVAL_SOURCES})"
        )
        batch.drop_column("room_resume_encrypted")
        batch.drop_column("room_assignment_id")
    for table in reversed(_TABLES):
        op.drop_table(table)
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION moldy_immutable_room_execution()")
        op.execute("DROP FUNCTION moldy_check_room_binding_agent()")
    with op.batch_alter_table("rooms") as batch:
        batch.drop_constraint("ck_rooms_spend_cap", type_="check")
        batch.drop_column("spend_cap_usd")
        batch.drop_constraint("ck_rooms_work_generation", type_="check")
        batch.drop_column("work_generation")
    for table, name, _columns in reversed(_EXECUTION_REFERENCE_INDEXES):
        op.drop_index(name, table_name=table)
