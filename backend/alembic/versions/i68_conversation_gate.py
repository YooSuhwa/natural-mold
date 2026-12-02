"""Record admission and request digest versions alongside existing chat rows."""

import sqlalchemy as sa

from alembic import op

revision = "i68_conversation_gate"
down_revision = "i67_workflow_edit_conversation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conversation_run_inputs", sa.Column("admission_policy_version", sa.String(64)))
    op.add_column(
        "conversation_run_inputs", sa.Column("admission_inspection_status", sa.String(24))
    )
    op.add_column(
        "conversation_run_inputs", sa.Column("admission_detector_version", sa.String(128))
    )
    op.add_column("conversation_run_inputs", sa.Column("admission_policy_snapshot", sa.JSON()))
    op.create_check_constraint(
        "ck_run_inputs_admission_pin",
        "conversation_run_inputs",
        """
        (
            admission_policy_version IS NULL AND admission_inspection_status IS NULL
            AND admission_detector_version IS NULL AND admission_policy_snapshot IS NULL
        ) OR (
            admission_policy_version IS NOT NULL AND length(admission_policy_version) = 64
            AND admission_inspection_status IS NOT NULL
            AND (
                admission_policy_snapshot IS NULL OR (
                    (admission_policy_snapshot ->> 'version') IS NOT NULL
                    AND (admission_policy_snapshot ->> 'version') = admission_policy_version
                )
            )
            AND (
                (
                    admission_inspection_status = 'not_required'
                    AND admission_detector_version IS NULL
                )
                OR (
                    admission_inspection_status = 'complete'
                    AND admission_policy_snapshot IS NOT NULL
                    AND admission_detector_version IS NOT NULL
                    AND length(admission_detector_version) > 0
                    AND (admission_policy_snapshot ->> 'detector_version') IS NOT NULL
                    AND admission_detector_version =
                        (admission_policy_snapshot ->> 'detector_version')
                )
            )
        )
        """,
    )
    op.add_column(
        "ag_ui_command_receipts",
        sa.Column(
            "request_digest_version", sa.String(40), nullable=False, server_default="sha256-v1"
        ),
    )


def downgrade() -> None:
    # Removing a keyed receipt's version would make a future upgrade label it as SHA-256.
    bind = op.get_bind()
    bind.execute(sa.text("SET LOCAL row_security = off"))
    bind.execute(
        sa.text(
            "LOCK TABLE conversation_run_inputs, ag_ui_command_receipts IN ACCESS EXCLUSIVE MODE"
        )
    )
    if bind.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM conversation_run_inputs "
            "WHERE admission_policy_version IS NOT NULL) OR EXISTS ("
            "SELECT 1 FROM ag_ui_command_receipts WHERE request_digest_version <> 'sha256-v1')"
        )
    ):
        raise RuntimeError("Conversation admission pins or versioned receipts are still in use")
    op.drop_constraint("ck_run_inputs_admission_pin", "conversation_run_inputs", type_="check")
    op.drop_column("conversation_run_inputs", "admission_policy_version")
    op.drop_column("conversation_run_inputs", "admission_inspection_status")
    op.drop_column("conversation_run_inputs", "admission_detector_version")
    op.drop_column("conversation_run_inputs", "admission_policy_snapshot")
    op.drop_column("ag_ui_command_receipts", "request_digest_version")
