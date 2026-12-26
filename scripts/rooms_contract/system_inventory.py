"""Rooms inventory of persisted IDs that can restart work without a browser request.

Each row names the present source hooks and the required decision when the parent
conversation has source=room. The runtime tests exercise the corresponding authority
checks at the assignment, queue, worker, and approval boundaries.
"""

POLICIES = {
    "assignment": (
        "Resolve company, organization, room, thread, assignment, assignee, requester and "
        "current turn through the persisted binding. Recheck membership, agent access, "
        "run/input identity and the applicable Gate proof before reading payloads or executing. "
        "A missing, stale or revoked binding stops the operation."
    ),
    "approval": (
        "Match the approval to the exact current physical run, interrupt, requester and "
        "assignment. Revalidate room and agent authority immediately before view, notification "
        "or decision. A stale or revoked request can be closed without resuming or disclosing."
    ),
    "personal": (
        "Exclude a room as origin, target or ancestor. Produce no room-derived payload, "
        "cross-conversation delivery, follow-up or run."
    ),
    "terminal": (
        "Apply idempotent terminal bookkeeping to the exact owned rows. No new run, "
        "model/tool call or publication of raw room contents."
    ),
    "dispatch": (
        "Pass durable references to the source-aware authority boundary. A scan, job payload, "
        "lease, worker or platform session cannot itself authorize reading or executing."
    ),
    "journal": (
        "Bind command receipts, immutable revisions and body-free events to the same room. "
        "Serialize writes and their wakeup in the transaction that owns the change."
    ),
}

ENTRIES = {
    "main._lifespan_started": (
        "dispatch",
        "sweep_stale_conversation_runs recover_conversation_queue",
    ),
    "scheduler_runtime.run_leader_scheduler_job": (
        "dispatch",
        "recover_conversation_queue sweep_stale_conversation_runs sweep_recoverable_chat_runs "
        "recover_room_work recover_room_statuses recover_room_results "
        "sweep_approvals resume_workflow_chats orphan_attachment_gc_run",
    ),
    "scheduler.recover_conversation_queue": ("dispatch", "recover_conversation_queue"),
    "scheduler.recover_room_work": (
        "dispatch",
        "recover_room_assignment_lifecycle recover_room_commands recover_parked_peer_children "
        "recover_collaboration_plans recover_waiting_room_assignments",
    ),
    "scheduler.sweep_stale_conversation_runs": ("dispatch", "sweep_stale_conversation_runs"),
    "scheduler.sweep_recoverable_chat_runs": ("dispatch", "sweep_recoverable_chat_runs"),
    "services.conversation_run_queue_worker.dispatch_next_for_conversation": (
        "assignment",
        "pending_room_input room_context_for_input resolve_conversation_actor "
        "claim_next_input verified_control_version room_job_type enqueue_run launch_claimed_input",
        "Recover room context before claiming pending work or creating its job.",
    ),
    "services.conversation_run_queue_claim.claim_next_input": (
        "assignment",
        "room_conversation_busy queue_admission_policy admit_chat_execution "
        "admit_room_input_execution bind_room_queue_run",
        "Only the assignee's eligible turn can convert a checked input to one run.",
    ),
    "services.conversation_run_queue_worker_metadata.authorize_queue_target": (
        "assignment",
        "conversation_input_parent private_run_predicate resolve_private_actor "
        "room_context_for_run",
        "Match the room binding to the actual conversation, input, run and execution owner.",
    ),
    "services.conversation_run_queue_launch.launch_claimed_input": (
        "dispatch",
        "_launch_with_model",
    ),
    "services.conversation_run_queue_launch.launch_claimed_input_here": (
        "dispatch",
        "_launch_with_model",
    ),
    "services.conversation_run_queue_launch._launch_with_model": (
        "dispatch",
        "_launch_claimed_input",
        "Start again from the first check after a model was chosen for the question.",
    ),
    "services.conversation_run_queue_launch._launch_claimed_input": (
        "assignment",
        "authorize_queue_target queue_admission_policy enqueue_run start_conversation_run",
        "Recheck binding on the API and leased-worker paths before opening stored input.",
    ),
    "services.conversation_run_queue_launch._fail_claimed_input": (
        "terminal",
        "load_queue_input_identity",
    ),
    "services.conversation_run_queue_recovery.recover_conversation_queue": (
        "dispatch",
        "recover_waiting recover_task_results recover_replies recover_terminal_steers "
        "recover_goal_attempts recover_ag_ui_deliveries terminalize_orphaned_prepared_runs "
        "finalize_workerless_cancel_before_start launch_claimed_input "
        "dispatch_next_for_conversation",
    ),
    "conversation_runs.jobs.enqueue_run": (
        "assignment",
        "_run_binding _bound_job_type _job_input_matches_room enqueue",
        "Keep job payload reference-only. Job creation must bind to the same turn and Gate pin.",
    ),
    "conversation_runs.jobs.enqueue_stored_run": (
        "assignment",
        "owned_input_predicate enqueue_run",
    ),
    "conversation_runs.jobs.register_jobs": ("dispatch", "CHAT_JOBS job:name/run_job"),
    "conversation_runs.jobs._bound_job_type": (
        "assignment",
        "ROOM_SOURCE restore_admission_policy from_snapshot verified_control_version "
        "room_job_type protected_job_type",
    ),
    "conversation_runs.jobs.room_job_type": (
        "dispatch",
        "verified_control_version ROOM_TEXT_CONTROL_JOB ROOM_TEXT_RUN_JOB ROOM_RUN_JOB "
        "LEGACY_GATED_ROOM_RUN_JOB PREVIOUS_GATED_ROOM_RUN_JOB GATED_ROOM_RUN_JOB",
    ),
    "conversation_runs.jobs.run_job": ("dispatch", "holding_job_lease _hold_run"),
    "conversation_runs.jobs._hold_run": (
        "dispatch",
        "_state _start _take_over is_room settle_reclaimed",
        "Polling, lease loss and retried completion never confer execution authority.",
    ),
    "conversation_runs.jobs._state": (
        "assignment",
        "_run_binding _bound_job_type _job_input_matches_room",
        "Job attempt and Gate-compatible job type must still match the physical run.",
    ),
    "conversation_runs.jobs._start": (
        "dispatch",
        "launch_claimed_input_here dispatch_ag_ui_run_here",
    ),
    "conversation_runs.jobs._take_over": (
        "dispatch",
        "recover_stale_chat_runs terminalize_orphaned_prepared_runs mark_stale_active_runs",
    ),
    "services.conversation_run_worker.start_conversation_run": (
        "assignment",
        "load_agent_tree_for_execution lock_executable_run run_owned_task",
        "Keep CHAT/chat runtime identity separate from room authority and protection path.",
    ),
    "services.conversation_run_recovery.sweep_recoverable_chat_runs": (
        "dispatch",
        "recover_stale_chat_runs",
    ),
    "services.conversation_run_recovery.recover_stale_chat_runs": ("dispatch", "_recover"),
    "services.conversation_run_recovery._recover": (
        "assignment",
        "resolve_conversation_actor room_context_for_run lock_executable_run "
        "guardrails_for_takeover configure_room_text configure_room_news selected_room_news "
        "bind_configured_room_news "
        "resolve_recovery_checkpoint start_conversation_run",
        "Authorize before opening a checkpoint. An ambiguous prior side effect cannot be replayed.",
    ),
    "services.conversation_run_creation_persistence.sweep_stale_conversation_runs": (
        "dispatch",
        "terminalize_orphaned_prepared_runs recover_stale_chat_runs mark_stale_active_runs",
    ),
    "services.conversation_run_creation_persistence.mark_stale_active_runs": (
        "terminal",
        "transition_run finalize_run_outputs_for_status",
    ),
    "services.conversation_run_prepared_recovery.terminalize_orphaned_prepared_runs": (
        "terminal",
        "_candidates _terminalize",
    ),
    "services.conversation_run_prepared_recovery._terminalize": (
        "terminal",
        "room_context_for_run lock_executable_run terminalize_denied_orphan transition_run",
    ),
    "services.conversation_run_prepared_denied_recovery.terminalize_denied_orphan": (
        "terminal",
        "lock_orphan_for_terminal_status locked_orphan_lease_missing transition_run",
    ),
    "services.conversation_run_cancellation_recovery.finalize_workerless_cancel_before_start": (
        "terminal",
        "lock_maintenance_conversation transition_run",
    ),
    "services.ag_ui_deferred_delivery.recover_ag_ui_deliveries": (
        "dispatch",
        "bound_deliveries dispatch_ag_ui_run",
    ),
    "services.ag_ui_deferred_delivery.dispatch_ag_ui_run": ("dispatch", "_company _start_delivery"),
    "services.ag_ui_deferred_delivery.dispatch_ag_ui_run_here": (
        "dispatch",
        "_company _start_delivery",
    ),
    "services.ag_ui_deferred_delivery._start_delivery": (
        "personal",
        "_prepare start_conversation_run",
        "Reject personal AG-UI command delivery to a hidden room thread, including recovery.",
    ),
    "services.ag_ui_deferred_delivery._prepare": (
        "personal",
        "require_private_conversation open_delivery enqueue_run prepare_resume_delivery",
    ),
    "services.ag_ui_deferred_delivery._fail_before_start": ("terminal", "transition_run"),
    "services.conversation_resume_execution.resume_conversation": (
        "personal",
        "require_unprotected_resume claim_resume enqueue_stored_run start_conversation_run",
        "Only the room decision channel can admit a room resume.",
    ),
    "services.conversation_run_steer_rollover.queue_at_end": (
        "personal",
        "enqueue_input_with_result",
        "Only an authorized personal conversation can roll over an unresolved instruction.",
    ),
    "services.conversation_run_steer_rollover.reconcile_terminal_steers": (
        "personal",
        "_reconcile",
    ),
    "services.conversation_run_steer_rollover._reconcile": (
        "personal",
        "lock_steer_conversation lock_executable_run pending_approval_batch queue_at_end",
    ),
    "services.conversation_run_steer_rollover.settle_terminal_steers": (
        "personal",
        "reconcile_terminal_steers",
    ),
    "services.conversation_run_steer_rollover.recover_terminal_steers": (
        "dispatch",
        "settle_terminal_steers",
    ),
    "services.conversation_run_worker.start_conversation_run.run_owned_task": (
        "assignment",
        "_run_conversation",
    ),
    "routers.conversation_run_inputs.resume_conversation_run_inputs": (
        "personal",
        "dispatch_next_for_conversation",
    ),
    "routers.conversation_run_inputs.promote_conversation_run_input": (
        "personal",
        "dispatch_next_for_conversation",
    ),
    "routers.tool_connection_waits.cancel_tool_connection_wait": (
        "personal",
        "dispatch_next_for_conversation",
    ),
    "services.tool_connection_wait_worker.wake_queue": (
        "personal",
        "dispatch_next_for_conversation",
    ),
    "routers.independent_chat_jobs.create_job": ("personal", "enqueue_run launch_claimed_input"),
    "services.ag_ui_start.wake_queued_start": ("personal", "dispatch_next_for_conversation"),
    "services.ag_ui_submission.accept_ag_ui_command": ("personal", "enqueue_run"),
    "services.ag_ui_submission.submit_ag_ui_run": ("personal", "dispatch_ag_ui_run"),
    "services.ag_ui_server_submission.submit_server_ag_ui_command": (
        "personal",
        "dispatch_ag_ui_run dispatch_next_for_conversation",
    ),
    "services.conversation_run_steers.submit_user_steer": (
        "personal",
        "dispatch_next_for_conversation",
    ),
    "services.conversation_run_steers.release_held_steers": (
        "personal",
        "pending_approval_batch",
        "Room admissions return before the personal held-instruction release.",
    ),
    "services.conversation_run_steers.claim_steers_for_model": (
        "personal",
        "resolve_private_actor lock_steer_conversation _lock_target_run _require_steerable",
    ),
    "services.conversation_run_steers.confirm_applied_steers": (
        "terminal",
        "_require_worker_ownership",
    ),
    "services.conversation_run_creation.create_run_from_locked_proof": (
        "assignment",
        "require_live require_scope held_conversation require_room_run_admission "
        "capture_new_run release_held_steers",
        "Only a bound admission creates a room run. Skip the personal goal and Steer callbacks.",
    ),
    "services.run_feature_settings.configure_run_steering": (
        "personal",
        "room_execution run_feature CONVERSATION_STEERS",
    ),
    "jobs.worker.Worker.run_once": ("dispatch", "claim_batch _run"),
    "jobs.worker.Worker._run": ("dispatch", "JobContext handler"),
    "jobs.service.claim_batch": (
        "dispatch",
        "Claim Job",
        "A lease routes a job but does not authorize its input or output.",
    ),
    "services.room_work_lifecycle.recover_room_assignment_lifecycle": (
        "dispatch",
        "platform_session tenant_session reconcile_room_assignment_lifecycle",
    ),
    "services.room_work_lifecycle.reconcile_room_assignment_lifecycle": (
        "assignment",
        "lock_room_assignment_for_maintenance _check_lifecycle",
    ),
    "services.room_work_lifecycle._check_lifecycle": (
        "assignment",
        "load_room_work_actor stop_assignment _restore_wait",
        "A permission change stops the attempt. A temporary hold cannot start its worker.",
    ),
    "services.room_work_command_recovery.recover_room_commands": (
        "dispatch",
        "platform_session tenant_session advance_room_work_command",
    ),
    "services.room_work_commands.apply_room_work_command": (
        "assignment",
        "command_scope expect _apply",
    ),
    "services.room_work_commands.advance_room_work_command": (
        "assignment",
        "command_scope _terms check_deferred_room_message _stop_or_rotate",
    ),
    "services.room_work_consent.recheck_room_command_consent": (
        "assignment",
        "require_room_work_actor consent_terms",
        "Before execution, compare the current connection terms with the requester's consent.",
    ),
    "services.room_work_commands._terms": ("assignment", "_user_scope require_room_work_actor"),
    "services.room_work_command_scope.command_scope": (
        "assignment",
        "lock_room_command authorize_room active_period member_period_id work_generation",
    ),
    "services.room_work_command_scope.active_period": (
        "assignment",
        "room_execution_period rooms_multiplayer room_not_found",
    ),
    "services.room_collaboration.start_direct_synthesis": (
        "assignment",
        "timeline_scope start_plan target_agent_ids",
        "Bind synthesis to the requester's declared agents and current timeline scope.",
    ),
    "services.room_automation_grants._connection_terms": (
        "assignment",
        "load_room_work_actor require_room_writable",
        "Require a live fixed-owner source, Room enrollment, and explicitly selected connections.",
    ),
    "services.room_automations.fire": (
        "dispatch",
        "claim_command finish_command require_room_control_workers",
        "Deduplicate the token-authenticated or scheduled occurrence under the original owner's grant.",
    ),
    "services.room_automations.recent_occurrences": (
        "assignment",
        "room_execution_period",
        "Return occurrence anchors only to the original owner in their original membership period.",
    ),
    "services.room_automations.stop": (
        "assignment",
        "room_execution_period",
        "Require the original owner and membership period when stopping a Room grant.",
    ),
    "services.room_automations.list_owned.snapshot": (
        "assignment",
        "room_execution_period",
        "Scope grants to their original owner, organization, and membership period.",
    ),
    "services.room_collaboration.participant_pin": (
        "assignment",
        "load_room_work_actor require_room_writable consent_terms",
        "Bind each candidate's current room membership, company policy and billing identity.",
    ),
    "services.room_task_controls.execute_task_control": (
        "assignment",
        "authorize_task_control timeline_scope plan_token start_plan",
        "Confirm the exact recommendation only under its original requester's current scope.",
    ),
    "services.room_collaboration_recovery.advance_plan": (
        "assignment",
        "lock_room_command timeline_scope participant_pin resolve_public_result_reply execute_task_control",
        "Check the live requester and exact published dependencies before starting a successor.",
    ),
    "services.room_collaboration_recovery.recover_collaboration_plans": (
        "dispatch",
        "platform_session tenant_session advance_plan",
    ),
    "services.room_peer_recovery.recover_parked_peer_children": (
        "dispatch",
        "platform_session tenant_session start_parked_peer_child record_child_reply "
        "retire_failed_peer retire_ended_parent",
    ),
    "services.room_work_recovery.recover_waiting_room_assignments": (
        "dispatch",
        "platform_session ready_room_assignment_ids tenant_session dispatch_room_assignment "
        "settle_queued_dispatch_denial",
    ),
    "services.room_work_dispatch_denial.settle_queued_dispatch_denial": (
        "terminal",
        "lock_room_command load_room_work_actor require_room_writable claim_room_assignment_slot "
        "waiting_room_answer assignment_message_policy fail_unlaunched_work",
        "Retire a stale queued attempt only after rechecking its own input or pending decision.",
    ),
    "services.conversation_run_queue_worker._room_claim_denied": (
        "terminal",
        "settle_room_queue_denial",
    ),
    "services.room_input_denial.settle_room_queue_denial": (
        "terminal",
        "session_tenant _pending_inputs _denial room_context_for_input "
        "reconcile_room_assignment_lifecycle",
        "Retire the bound denied delivery. A temporary outage leaves the work retryable.",
    ),
    "services.room_work_budget.reserve_room_run_budget": (
        "assignment",
        "claimed_room_input_source _check_automatic_turn _check_capacity RoomAssignmentRun "
        "physical_output_eligible ROOM_CONTROL_METADATA_KEY ROOM_CONTROL_VERSION",
        "Debit and persist one physical run link under the request and room limits.",
    ),
    "approvals.room_native_peer.pending_peer_review": (
        "approval",
        "room_context_for_approval room_checkpoint_interrupts peer_wait_reason "
        "current_peer_question checked_message_text",
        "Only the requester can inspect the pending peer call.",
    ),
    "services.room_peer_transcript.peer_transcript": (
        "approval",
        "room_policy_semantic_digest checked_peer_source authorize_result_preview "
        "resolve_public_result_reply checked_message_text",
        "Recheck the original question and only expose a reply in its authorized result scope.",
    ),
    "services.room_peer_summary.peer_exchanges": (
        "approval",
        "load_room_work_actor assignment_detail_authority assignment_policy_current "
        "public_peer_origin",
        "Expose exchange metadata only within its admitted and current audience.",
    ),
    "services.room_peer_summary.public_peer_origin": (
        "assignment",
        "current_room_result_is_public",
        "Verify the fixed parent's physical input grade.",
    ),
    "services.room_handoffs.checked_handoff": (
        "assignment",
        "load_room_work_actor require_room_writable resolve_public_result_reply "
        "latest_room_result_run checked_message_text tool_risk_from_settings",
        "Bind the published predecessor, original requester and live recipient before handoff.",
    ),
    "services.room_peer_child.current_peer_question": (
        "assignment",
        "load_room_work_actor require_room_writable assignment_policy_current "
        "peer_decision checked_message_text open_delivery",
        "Verify the parked parent, requester, live target and encrypted question before each delivery.",
    ),
    "agent_runtime.room_peer_tool.RoomPeerTool.for_config.ask": (
        "dispatch",
        "replaying_peer_wait admit_peer_question interrupt read_worker_peer_reply",
    ),
    "services.room_peer_reply.read_worker_peer_reply": (
        "assignment",
        "recheck_room_execution acquire_execution_proof lock_room_dispatch_owner "
        "peer_reply_pointer _result recovery_digest",
    ),
    "services.room_peer_reply.record_child_reply": (
        "assignment",
        "lock_room_command room_context_for_run latest_room_result_run room_checkpoint_interrupts "
        "admit_private_delivery",
    ),
    "services.room_peer_reply._result": (
        "assignment",
        "room_execution_preflight_current checked_peer_source authorize_result_preview_source "
        "latest_room_result_run checked_message_text",
    ),
    "services.room_peer_delegations.admit_peer_question": (
        "assignment",
        "load_room_work_actor require_room_writable recheck_room_execution "
        "acquire_execution_proof lock_room_dispatch_owner recheck_room_policy "
        "peer_decision peer_ancestry allowed_peer_target check_assignment_budget admit_private_delivery",
        "Bind a checked peer question to the live parent worker and current target authority.",
    ),
    "services.room_work.create_room_request": ("assignment", "freeze_request_budget"),
    "services.room_work.admit_room_request": (
        "assignment",
        "lock_room_command _target require_admitted_room_message "
        "create_room_request check_assignment_budget _new_attempt dispatch_room_assignment",
    ),
    "services.room_work._target": ("assignment", "load_room_work_actor require_room_writable"),
    "services.room_work.rotate_attempt": (
        "assignment",
        "lock_room_command _target check_assignment_budget rotation_supplement "
        "_new_attempt dispatch_room_assignment",
        "Retry and reassignment create a new attempt. Existing sibling tasks stay bound.",
    ),
    "services.room_work.dispatch_room_assignment": (
        "assignment",
        "_request_actor lock_room_command _target check_dispatch_budget "
        "claim_room_assignment_slot room_context_for_assignment "
        "admit_room_resume deliver_room_input",
    ),
    "services.room_assignment_inbox.deliver_room_input": (
        "assignment",
        "require_room_work_actor _bind_attempt room_context_for_assignment "
        "RoomAssignmentInput post_to_inbox",
    ),
    "services.room_work_queue.claim_room_assignment_slot": (
        "assignment",
        "lock_room_command ready_room_assignment_ids",
    ),
    "services.agent_execution_acceptance._admit_room_execution": (
        "assignment",
        "acquire_execution_proof issue_room_run_admission _accept_execution",
    ),
    "services.room_run_admission.issue_room_run_admission": (
        "assignment",
        "require_live require_scope covers_conversation RoomRunAdmission",
        "Bind the checked input or confirmed interrupt to one live transaction before admission.",
    ),
    "services.room_queue_binding.bind_room_queue_run": (
        "assignment",
        "conversation_not_found reserve_room_run_budget",
    ),
    "authz.room_work_provenance_scope.confirmed_work_period": (
        "assignment",
        "confirmed_periods RoomMemberPeriod user_id",
        "Select only the eligible period for the original requester in this company and room.",
    ),
    "authz.room_work_provenance_scope.room_execution_period": (
        "assignment",
        "confirmed_work_period private_scope_predicate RoomMemberPeriod",
    ),
    "authz.room_work_provenance_scope.claimed_room_input_source": (
        "assignment",
        "ConversationRunInput RoomDelivery RoomAssignmentRun",
        "Match the claimed input to its physical run and accepted delivery or resumed parent.",
    ),
    "conversation_gate.room_delivery.require_admitted_room_message": (
        "assignment",
        "read_execution_text _check_product_agents _message_policy",
    ),
    "conversation_gate.room_delivery.check_room_retry_input": (
        "assignment",
        "check_room_control_input current_version",
    ),
    "conversation_gate.room_delivery.check_room_control_input": (
        "assignment",
        "read_execution_text _check_product_agents _message_policy room_text_commands_available",
    ),
    "conversation_gate.room_delivery.check_deferred_room_message": (
        "assignment",
        "read_execution_text _message_policy RoomMessage requester_user_id member_period_id",
        "Recheck the pending command's original actor, message and target set before rotation.",
    ),
    "conversation_gate.room_delivery._message_policy": (
        "assignment",
        "room_execution_period room_policy_semantic_digest read_room_publication_policy "
        "read_admission_policy recheck_policy_dependencies inspect_text",
    ),
    "conversation_gate.room_delivery._delivery_value": (
        "assignment",
        "recheck_room_execution_locked assignment_message_policy _supplemented_input",
    ),
    "conversation_gate.room_delivery.assignment_message_policy": (
        "assignment",
        "read_execution_text _recipient_command _message_policy",
    ),
    "conversation_gate.room_delivery.verify_room_input": (
        "assignment",
        "_delivery_value _check_stored_input",
    ),
    "conversation_gate.room_delivery.record_room_input": (
        "assignment",
        "_delivery_value _check_stored_input ConversationRunInput",
    ),
    "authz.room_execution_scope._resolve": (
        "assignment",
        "load_execution_rows load_room_work_actor resolve_agent_run_identity "
        "check_instruction_pin load_run_control_version RoomExecutionContext _remember",
    ),
    "authz.room_execution_scope.require_room_work_actor": (
        "assignment",
        "load_room_work_actor require_room_writable",
    ),
    "authz.room_work_audience._require_run_detail": (
        "assignment",
        "load_room_work_actor resolve_agent_run_identity room_not_found",
        "An internal run detail is bound to the original requester's current membership.",
    ),
    "authz.room_execution_provenance.load_execution_rows": (
        "assignment",
        "_assignment _input _delivery _physical _matches_attempt _check_approval "
        "_require_run_lineage _require_recorded_interrupt check_room_question_wait",
        "Reconstruct the requested attempt and its exact run, delivery, approval or question.",
    ),
    "authz.conversation_scope.readable_conversation": (
        "assignment",
        "RoomExecutionContext recheck_room_execution recheck_room_execution_locked",
    ),
    "authz.organization_execution_gateway._acquire": (
        "assignment",
        "_lock_active_room recheck_room_execution recheck_room_execution_locked",
    ),
    "guardrails.pinning._latest_pinned": (
        "assignment",
        "recheck_room_execution RoomAssignmentRun _from_snapshot admission_policy_for_run",
        "A resumed room worker inherits the verified interrupted parent's policy.",
    ),
    "agent_runtime.lease_dispatch_permit.open_dispatch_permit": (
        "assignment",
        "recheck_room_execution recheck_material_bytes recheck_locked_clock recheck_locked_news "
        "recheck_locked_materials lock_room_dispatch_owner reserve_locked_supplements",
        "A provider or tool dispatch permit retains the original room binding.",
    ),
    "agent_runtime.room_call_guard.RoomCallGuard.verify": (
        "assignment",
        "_dispatch_session recheck_room_execution recheck_room_actor acquire_execution_proof "
        "recheck_material_bytes recheck_locked_clock recheck_locked_news recheck_locked_materials "
        "reserve_locked_supplements",
    ),
    "agent_runtime.room_call_guard._dispatch_session": (
        "assignment",
        "tenant_session stop_room_dispatch_retry",
    ),
    "services.conversation_run_state.transition_run": (
        "terminal",
        "observe_room_run",
        "Project the matched physical run transition to its assignment before committing.",
    ),
    "services.room_assignment_run_state.observe_room_run": (
        "terminal",
        "room_run_projection_tenant session_tenant mark_followup_review mark_linked_held_review "
        "_project",
    ),
    "services.room_assignment_run_state._project": (
        "terminal",
        "park_room_interrupt _unconfirmed_effect finish_requested_stop",
    ),
    "conversation_runs.triggers.register_jobs": ("personal", "job:TRIGGER_JOB/run_trigger_job"),
    "conversation_runs.triggers.run_trigger_job": ("personal", "execute_trigger"),
    "agent_api.run_jobs.register_jobs": ("personal", "job:API_JOB/run_wait_job"),
    "agent_api.run_jobs.run_wait_job": (
        "personal",
        "stored_api_key_principal prepare_accepted_wait execute_owned_wait",
    ),
    "workflows.runner.register_jobs": ("personal", "job:RUN_JOB/run_job"),
    "workflows.runner.run_job": ("personal", "_locked _context _advance"),
    "workflows.agent_step.prepare": (
        "personal",
        "build_agent_config_for_loaded_agent accept_owned_execution",
    ),
    "services.memory_trigger_memo.register_jobs": ("personal", "job:TRIGGER_MEMO_JOB/_run_job"),
    "services.memory_consolidation.register_jobs": ("personal", "job:CONSOLIDATE_JOB/_run_job"),
    "tool_gateway.descriptions.register_jobs": ("personal", "job:JOB/run_job"),
    "tool_gateway.descriptions.run_job": (
        "personal",
        "check_canceled _approved _unsafe _describe commit",
    ),
    "services.memory_index.register_jobs": ("personal", "job:INDEX_JOB/_run"),
    "jobs.builtin.register_builtin": (
        "dispatch",
        "job:PROBE/_probe job:JOB/inspect",
        "The health probe and tenant-scoped skill inspector accept no room identifiers.",
    ),
}
