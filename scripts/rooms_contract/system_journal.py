"""Persisted Rooms command and event boundaries, including background callers."""

ENTRIES = {
    "services.room_journal.lock_journal_writer": ("journal", "room_command_held lock_room_command"),
    "services.room_journal.command_digests": ("journal", "ag_ui_request_digest receipt_digests"),
    "services.room_journal._lookup": ("journal", "RoomCommandReceipt compare_digest select"),
    "services.room_journal.lookup_command": ("journal", "command_digests _lookup"),
    "services.room_journal.claim_command": (
        "journal",
        "command_digests lock_journal_writer _lookup write:RoomCommandReceipt flush",
    ),
    "services.room_journal.finish_command": (
        "journal",
        "RESULT_IDS _uuid_string WORK_STATUSES _invalid _conflict flush",
    ),
    "services.room_journal.append_event": (
        "journal",
        "lock_journal_writer RoomCommandReceipt RoomMessageVersion RoomRequest "
        "write:RoomEvent _scope flush announce room_wake_key",
    ),
    "services.room_commands.submit_room_command": (
        "journal",
        "prepare_reply_anchor prepare_room_publish_access prepare_room_answer_access "
        "_authorize lookup_command _prepare "
        "lock_room_command claim_command finish_command commit",
    ),
    "services.room_commands._prepare": (
        "dispatch",
        "task_control_starts_work require_room_text_workers prepare_room_answer "
        "prepare_room_followup",
    ),
    "conversation_gate.room_text.require_room_text_workers": (
        "dispatch",
        "require_room_control_workers",
    ),
    "conversation_gate.room_text.inspect_room_text": (
        "assignment",
        "require_room_text_workers inspect_with_observations _seal",
    ),
    "services.conversation_gate_admin._view": ("dispatch", "require_room_control_capable_workers"),
    "services.conversation_gate_admin.update": ("dispatch", "require_room_control_capable_workers"),
    "services.conversation_gate_preview.preview": (
        "dispatch",
        "require_room_control_capable_workers",
    ),
    "conversation_runs.site.require_room_text_capable_workers": (
        "dispatch",
        "_require_room_workers ROOM_TEXT_RUN_JOB",
    ),
    "conversation_gate.room_delivery._check_product_agents": (
        "assignment",
        "lock_room_agent_trees require_room_text_middleware",
    ),
    "authz.organization_execution_gateway.lock_room_agent_trees": (
        "assignment",
        "current_state live_proof read_agent_tree _lock_agent_ids",
    ),
    "agent_runtime.room_text_surface.configure_room_text": (
        "assignment",
        "require_room_text_middleware room_text_only",
    ),
    "services.conversation_run_owned_start.prepare_owned_start": (
        "assignment",
        "configure_room_text configure_room_news selected_room_news bind_configured_room_news "
        "require_room_resume",
    ),
    "services.prepared_run_adapter.PreparedRunResolver.__call__": (
        "assignment",
        "configure_room_text configure_room_news selected_room_news bind_configured_room_news",
    ),
    "services.room_assignment_status_journal.recover_room_statuses": (
        "journal",
        "platform_session tenant_session project_room_statuses commit",
    ),
    "services.room_assignment_status_journal.project_room_statuses": (
        "journal",
        "lock_journal_writer _anchor _publish_assignment_status append_wait_event "
        "RoomAssignmentStatusOutbox project_followup_reviews delete",
    ),
    "services.room_assignment_status_journal._publish_assignment_status": (
        "journal",
        "_append_status private_period_active coarse_changed",
    ),
    "services.room_assignment_status_journal.project_initial_room_statuses": (
        "journal",
        "verify_room_message_version _anchor _publish_assignment_status RoomAssignmentStatusOutbox",
    ),
    "services.room_progress_recovery.recover_room_progress": (
        "journal",
        "_owner_is_running room_context_for_run acquire_execution_proof recheck_room_policy "
        "load_room_run_progress_source checked_room_progress_text append_event commit",
    ),
    "services.room_assignment_status_journal._append_status": ("journal", "append_event"),
    "services.room_assignment_status_journal._anchor": (
        "journal",
        "RoomAssignment RoomRequest RoomMessageVersion RoomCommandReceipt "
        "RoomEvent RoomMemberPeriod",
    ),
    "services.room_message_versions.append_message_version": (
        "journal",
        "lock_journal_writer _verify_admission RoomMessageVersion refresh "
        "authored_in_period current_version flush",
    ),
    "services.room_message_versions._verify_admission": (
        "journal",
        "admitted_room_text admitted_room_text_digest room_policy_semantic_digest",
    ),
    "conversation_gate.room_message_source.read_execution_text": (
        "assignment",
        "RoomMessageVersion RoomCommandReceipt verify_room_message_version room_message_digest",
    ),
    "conversation_gate.room_message_source.verify_room_message_version": (
        "assignment",
        "RoomTextScope verify_room_text_digest ExecutionText",
    ),
    "conversation_gate.room_text.admitted_room_text": (
        "assignment",
        "_validated room_execution_period recheck_room_policy",
    ),
    "services.room_message_commands.apply_message": (
        "journal",
        "require_message_writable admitted_room_text bind_room_message append_message_version "
        "append_event admit_room_request",
    ),
    "services.room_metadata.apply_room_metadata": (
        "journal",
        "_authorize require_writable admitted_room_text pin_instruction_files append_event",
    ),
    "services.room_metadata._authorize": ("journal", "authorize_room room_execution_period"),
    "services.room_wait_event_source.append_wait_event": (
        "journal",
        "RoomAssignmentRun private_period_active ApprovalRequest RoomQuestionWait append_event",
    ),
    "services.room_message_command_access.authorize_message_command": (
        "assignment",
        "authorize_room command_period load_room_work_actor recheck_reply_anchor "
        "has_public_message_origin authored_in_period",
    ),
    "services.room_message_public_origin.has_public_message_origin": (
        "journal",
        "RoomMessageVersion RoomCommandReceipt RoomEvent member_period_id author_user_id",
    ),
    "services.room_message_command_access.command_period": ("journal", "room_execution_period"),
    "services.room_work_commands._check_retry_source": ("assignment", "check_room_retry_input"),
    "services.room_task_controls.authorize_task_control": (
        "assignment",
        "authorize_room _target_ids resolve_private_actor load_room_work_actor "
        "require_room_writable",
    ),
    "services.room_task_controls._check_control_source": (
        "assignment",
        "check_room_control_input RoomMessage",
    ),
    "conversation_gate.room_instructions.read_run_instructions": (
        "assignment",
        "recheck_room_execution _approved_version",
    ),
    "conversation_gate.room_instructions._approved_version": (
        "assignment",
        "verify_room_instruction read_room_publication_policy recheck_policy_dependencies",
    ),
    "services.room_work._new_attempt": (
        "assignment",
        "current_instruction_pin RoomAssignment authorize_assignment_materials "
        "assignment_output_eligible",
    ),
    "services.conversation_agent_context.resolve_agent_context": (
        "assignment",
        "read_run_instructions load_execution_conversation",
    ),
}
