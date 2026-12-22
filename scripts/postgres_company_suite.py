"""Fixed native registry for the B11/B12 company-administration PostgreSQL lane."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

COMPANY_ADMINISTRATION_MODULES: Final[tuple[str, ...]] = (
    "tests/authz/test_ag_ui_command_receipt_integration.py",
    "tests/authz/test_conversation_gate_postgres_replay.py",
    "tests/integration/test_execution_contract.py",
    "tests/integration/test_search_dispatch_pg.py",
    "tests/integration/test_skill_execution_rls.py",
    "tests/integration/test_conversation_gate_detector_setting.py",
    "tests/integration/test_conversation_gate_migration.py",
    "tests/integration/test_tenant_role_audit_migration.py",
    "tests/integration/test_room_schema_migration.py",
    "tests/integration/test_migrated_model_tables.py",
    "tests/integration/test_room_member_confirmation_migration.py",
    "tests/integration/test_room_work_migration.py",
    "tests/integration/test_room_work_constraints.py",
    "tests/integration/test_room_execution_lock_order.py",
    "tests/integration/test_room_execution_scope.py",
    "tests/integration/test_room_budget_locking.py",
    "tests/integration/test_room_usage_erasure.py",
    "tests/integration/test_room_direct_work_concurrency.py",
    "tests/integration/test_room_work_queue_concurrency.py",
    "tests/integration/test_room_approval_decision_race.py",
    "tests/integration/test_room_assignment_stop_lock.py",
    "tests/integration/test_room_journal_migration.py",
    "tests/integration/test_room_join_position.py",
    "tests/integration/test_room_file_migration.py",
    "tests/integration/test_room_journal_transactions.py",
    "tests/integration/test_room_timeline_projection_pg.py",
    "tests/integration/test_room_timeline_shared_reader.py",
    "tests/integration/test_room_assignment_status_outbox.py",
    "tests/integration/test_room_wait_event_source.py",
    "tests/integration/test_room_result_migration.py",
    "tests/integration/test_room_progress_migration.py",
    "tests/integration/test_room_supplement_migration.py",
    "tests/integration/test_room_instruction_file_migration.py",
    "tests/integration/test_room_table_grants.py",
    "tests/integration/test_room_member_period_drain.py",
    "tests/integration/test_room_membership_projection_recovery.py",
    "tests/integration/test_room_creation_confirmation_lock.py",
    "tests/integration/test_room_grant_exit_concurrency.py",
    "tests/integration/test_room_grant_period_concurrency.py",
    "tests/integration/test_room_sso_membership_rls.py",
    "tests/integration/test_conversation_gate_preview_rls.py",
    "tests/integration/test_conversation_gate_legacy_detector_retry.py",
    "tests/integration/test_conversation_gate_protected_retry.py",
    "tests/integration/test_web_changes.py",
    "tests/integration/test_conversation_gate_version_lock.py",
    "tests/authz/test_ag_ui_journal_integration.py",
    "tests/authz/test_ag_ui_read_access_integration.py",
    "tests/integration/test_ag_ui_read_disconnect.py",
    "tests/integration/test_conversation_read_audit.py",
    "tests/test_ag_ui_read_consumed_legacy.py",
    "tests/test_ag_ui_read_pending_native_legacy.py",
    "tests/test_ag_ui_snapshot_approval_decisions_http.py",
    "tests/authz/test_feature_defaults_migration.py",
    "tests/authz/test_ag_ui_queue_guard_migration_integration.py",
    "tests/integration/test_ag_ui_start_attachment_concurrency.py",
    "tests/integration/test_ag_ui_resume_http_concurrency.py",
    "tests/integration/test_ag_ui_archived_child_approval.py",
    "tests/test_ag_ui_deferred_dispatch_postgres.py",
    "tests/integration/test_child_task_concurrency.py",
    "tests/authz/test_company_administration_migration_integration.py",
    "tests/integration/test_research_search_postgres.py",
    "tests/authz/test_b04_write_serialization_integration.py",
    "tests/authz/test_registration_lock_order_integration.py",
    "tests/authz/test_tenant_member_exit_integration.py",
    "tests/authz/test_tenant_member_exit_authority_integration.py",
    "tests/authz/test_tenant_member_exit_races_integration.py",
    "tests/authz/test_tenant_member_exit_invitation_accept_first_integration.py",
    "tests/authz/test_tenant_member_exit_invitation_remove_first_integration.py",
    "tests/authz/test_tenant_organizations_integration.py",
    "tests/authz/test_tenant_organization_atomicity_integration.py",
    "tests/authz/test_company_admin_org_assignments_integration.py",
    "tests/authz/test_tenant_members_integration.py",
    "tests/authz/test_tenant_invitation_registration_integration.py",
    "tests/authz/test_tenant_invitation_accept_race_integration.py",
    "tests/authz/test_tenant_invitation_create_race_integration.py",
    "tests/authz/test_tenant_invitation_cleanup_integration.py",
    "tests/authz/test_tenant_invitation_member_exit_race_integration.py",
    "tests/authz/test_task10_authority_integration.py",
    "tests/authz/test_task10_chat_integration.py",
    "tests/authz/test_goal_rls_integration.py",
    "tests/authz/test_conversation_reference_rls.py",
    "tests/authz/test_goal_worker_race_integration.py",
    "tests/integration/test_goal_queue_denial.py",
    "tests/authz/test_chat_recovery_checkpoint_generation_integration.py",
    "tests/integration/test_chat_recovery_stream_retry.py",
    "tests/integration/test_chat_approval_transition_pg.py",
    "tests/integration/test_chat_image_description_receipts_postgres.py",
    "tests/integration/test_image_description_usage_settlement_pg.py",
    "tests/integration/test_chat_recovery_model_attempt_budget.py",
    "tests/integration/test_prepared_checkpoint_pg.py",
    "tests/authz/test_task10_queue_integration.py",
    "tests/authz/test_task10_external_integration.py",
    "tests/authz/test_task10_lifecycle_compat_integration.py",
    "tests/authz/test_platform_tenant_creation_integration.py",
    "tests/authz/test_platform_tenant_creation_rollback_integration.py",
    "tests/authz/test_platform_tenant_suspension_integration.py",
    "tests/authz/test_company_administration_http_integration.py",
    "tests/integration/test_tenant_session_scope_postgres.py",
    "tests/integration/test_refresh_company_exit_race.py",
    "tests/integration/test_catalog_access_boundary.py",
    "tests/authz/test_authz_core_migration_integration.py",
    "tests/authz/test_i06_rls_postgres_integration.py",
    "tests/authz/test_i06_checkpoint_audit_integration.py",
    "tests/authz/test_i06_identity_postgres_integration.py",
    "tests/authz/test_personal_tenant_rls_postgres_integration.py",
    "tests/authz/test_legacy_upgrade_http_integration.py",
    "tests/integration/test_jobs_postgres.py",
    "tests/integration/test_independent_chat_job_storage.py",
    "tests/integration/test_independent_delivery_lock.py",
    "tests/integration/test_moldy_access_postgres.py",
    "tests/integration/test_moldy_marker.py",
    "tests/integration/test_moldy_response_loss.py",
    "tests/integration/test_async_task_concurrency.py",
    "tests/integration/test_async_task_result_recovery.py",
    "tests/integration/test_async_task_stopping.py",
    "tests/integration/test_conversation_inbox_delivery.py",
    "tests/integration/test_conversation_message_replies.py",
    "tests/integration/test_conversation_message_sends.py",
    "tests/integration/test_conversation_inbox_migrations.py",
    "tests/integration/test_chat_unification_migration.py",
    "tests/integration/test_independent_chat_job_idempotency.py",
    "tests/integration/test_memory_recall_postgres.py",
    "tests/test_goal_sandbox_postgres.py",
    "tests/integration/test_conversation_sandbox_migration.py",
    "tests/integration/test_chat_notification_outbox.py",
    "tests/integration/test_member_limit_concurrency.py",
    "tests/integration/test_member_limit_settlement.py",
    "tests/integration/test_approval_recording_order.py",
    "tests/integration/test_prepared_recall_rls_postgres.py",
    "tests/integration/test_independent_notification_files.py",
    "tests/integration/test_tool_connection_wait_migration.py",
    "tests/integration/test_tool_connection_wait_cancel_concurrency.py",
    "tests/integration/test_tool_connection_wait_check_concurrency.py",
    "tests/integration/test_tool_connection_wait_submission_concurrency.py",
    "tests/integration/test_tool_connection_wait_creation_pg.py",
    "tests/integration/test_tool_connection_wait_cleanup_plan_pg.py",
    "tests/integration/test_tool_connection_wait_checkpoint_pg.py",
    "tests/integration/test_tool_connection_wait_connect_gap_pg.py",
    "tests/integration/test_skill_connection_wait_pg.py",
    "tests/integration/test_skill_binding_change_timezone_pg.py",
    "tests/integration/test_skill_evaluation_failover_pg.py",
    "tests/integration/test_skill_evaluation_workers_pg.py",
    "tests/integration/test_skill_intake_pg.py",
    "tests/integration/test_tool_receipt_auth_rejected_migration.py",
    "tests/integration/test_tool_manifest_pin_pg.py",
    "tests/integration/test_rls_lab_template.py",
    "tests/integration/test_spend_delivery.py",
    "tests/integration/test_agent_avatar_gc_rls_postgres.py",
)
COMPANY_ADMINISTRATION_LEGACY_NODES: Final[tuple[str, ...]] = (
    (
        "tests/authz/test_org_catalog_invitation_integration.py"
        "::test_live_catalog_scope_and_serialized_invitation_retries"
    ),
    (
        "tests/integration/test_agent_lifecycle_run_ownership.py"
        "::test_native_owner_rows_projection_and_foreign_ack_barrier"
    ),
    (
        "tests/integration/test_agent_lifecycle_chat_races.py"
        "::test_native_archive_first_config_first_and_recovery_zero_launch"
    ),
    (
        "tests/integration/test_agent_lifecycle_chat_races.py"
        "::test_native_launch_first_owner_cancels_and_acknowledges"
    ),
    (
        "tests/integration/test_agent_lifecycle_chat_races.py"
        "::test_native_revoked_inactive_recovery_preserves_history_without_payload_hydration"
    ),
    (
        "tests/integration/test_agent_lifecycle_api_races.py"
        "::test_native_api_archive_after_config_before_wait_invoke"
    ),
    (
        "tests/integration/test_agent_lifecycle_api_races.py"
        "::test_native_api_launch_first_archive_cancels_actual_stream_owner"
    ),
    (
        "tests/integration/test_agent_lifecycle_api_races.py"
        "::test_native_api_surfaces_keep_snapshot_after_envelope_detach"
    ),
    (
        "tests/integration/test_agent_lifecycle_trigger_races.py"
        "::test_native_scheduled_and_forced_runs_share_durable_ownership"
    ),
    (
        "tests/integration/test_agent_lifecycle_trigger_races.py"
        "::test_native_archive_first_and_config_first_never_invoke"
    ),
    (
        "tests/integration/test_agent_lifecycle_trigger_races.py"
        "::test_native_launch_first_cancels_local_owner_and_preserves_remote_owner"
    ),
    (
        "tests/integration/test_conversation_queue_concurrency.py"
        "::test_stop_and_claim_share_conversation_first_lock_order"
    ),
    (
        "tests/integration/test_conversation_queue_concurrency.py"
        "::test_concurrent_stop_steer_and_claim_do_not_deadlock_or_overlap"
    ),
)
COMPANY_ADMINISTRATION_TARGETS: Final[tuple[str, ...]] = (
    COMPANY_ADMINISTRATION_MODULES + COMPANY_ADMINISTRATION_LEGACY_NODES
)


def company_administration_argv(pytest_executable: str) -> list[str]:
    """Return the fixed child argv; no caller-supplied path or marker is accepted."""
    return [
        pytest_executable,
        "-q",
        "-p",
        "tests.postgres_execution_plugin",
        *COMPANY_ADMINISTRATION_TARGETS,
        "-m",
        "integration",
    ]


def _covers(target: str, node_id: str) -> bool:
    if "::" in target:
        return node_id == target or node_id.startswith(f"{target}[")
    return node_id.startswith(f"{target}::")


def company_selection_gaps(selected: Sequence[str]) -> list[str]:
    """Name each registered target with no selected node, plus any foreign selected node."""
    missing = [
        target
        for target in COMPANY_ADMINISTRATION_TARGETS
        if not any(_covers(target, node) for node in selected)
    ]
    foreign = [
        node
        for node in selected
        if not any(_covers(target, node) for target in COMPANY_ADMINISTRATION_TARGETS)
    ]
    return [f"missing:{target}" for target in missing] + [f"foreign:{node}" for node in foreign]
