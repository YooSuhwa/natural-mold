"""Rooms 3-0 inventory of persisted IDs that can restart work without a browser request.

Each row names the present source hooks and the required decision when the parent
conversation has source=room. Hooks describe main's existing behavior. Room authority
must be implemented and exercised by the corresponding assignment tests in 3-2.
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
}

# Each value is (policy, observed hooks[, entry-specific constraint]).
ENTRIES = {
    "main._lifespan_started": (
        "dispatch",
        "sweep_stale_conversation_runs recover_conversation_queue",
    ),
    "scheduler_runtime.run_leader_scheduler_job": (
        "dispatch",
        "recover_conversation_queue sweep_stale_conversation_runs sweep_recoverable_chat_runs "
        "sweep_approvals resume_workflow_chats",
    ),
    "scheduler.recover_conversation_queue": ("dispatch", "recover_conversation_queue"),
    "scheduler.sweep_stale_conversation_runs": ("dispatch", "sweep_stale_conversation_runs"),
    "scheduler.sweep_recoverable_chat_runs": ("dispatch", "sweep_recoverable_chat_runs"),
    "services.conversation_run_queue_worker.dispatch_next_for_conversation": (
        "assignment",
        "resolve_conversation_actor claim_next_input enqueue_run launch_claimed_input",
        "Recover room context before claiming pending work or creating its job.",
    ),
    "services.conversation_run_queue_claim.claim_next_input": (
        "assignment",
        "queue_admission_policy admit_chat_execution",
        "Only the assignee's eligible turn can convert a checked input to one run.",
    ),
    "services.conversation_run_queue_worker_metadata.authorize_queue_target": (
        "assignment",
        "conversation_input_parent private_run_predicate resolve_private_actor",
        "Match the room binding to the actual conversation, input, run and execution owner.",
    ),
    "services.conversation_run_queue_launch.launch_claimed_input": (
        "dispatch",
        "_launch_claimed_input",
    ),
    "services.conversation_run_queue_launch.launch_claimed_input_here": (
        "dispatch",
        "_launch_claimed_input",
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
        "_run_binding _bound_job_type enqueue",
        "Keep job payload reference-only. Job creation must bind to the same turn and Gate pin.",
    ),
    "conversation_runs.jobs.enqueue_stored_run": (
        "assignment",
        "owned_input_predicate enqueue_run",
    ),
    "conversation_runs.jobs.register_jobs": ("dispatch", "CHAT_JOBS job:name/run_job"),
    "conversation_runs.jobs.run_job": ("dispatch", "holding_job_lease _hold_run"),
    "conversation_runs.jobs._hold_run": (
        "dispatch",
        "_state _start _take_over settle_reclaimed",
        "Polling, lease loss and retried completion never confer execution authority.",
    ),
    "conversation_runs.jobs._state": (
        "assignment",
        "_run_binding _bound_job_type",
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
        "resolve_conversation_actor lock_executable_run guardrails_for_takeover "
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
        "lock_executable_run terminalize_denied_orphan transition_run",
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
        "approval",
        "require_unprotected_resume claim_resume enqueue_stored_run start_conversation_run",
        "A room approval uses only the dedicated decision channel after exact row revalidation.",
    ),
    "services.conversation_run_steer_rollover.queue_at_end": (
        "assignment",
        "enqueue_input_with_result",
        "Recheck original proof, assignment and current generation before requeuing held input.",
    ),
    "services.conversation_run_steer_rollover.reconcile_terminal_steers": (
        "assignment",
        "_reconcile",
    ),
    "services.conversation_run_steer_rollover._reconcile": (
        "assignment",
        "lock_executable_run pending_approval_batch queue_at_end",
    ),
    "services.conversation_run_steer_rollover.settle_terminal_steers": (
        "assignment",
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
    "routers.independent_chat_jobs.create_job": ("personal", "enqueue_run launch_claimed_input"),
    "services.ag_ui_start.wake_queued_start": ("personal", "dispatch_next_for_conversation"),
    "services.ag_ui_submission.submit_ag_ui_run": ("personal", "dispatch_ag_ui_run enqueue_run"),
    "services.conversation_run_steers.submit_user_steer": (
        "personal",
        "dispatch_next_for_conversation",
    ),
    "services.conversation_run_steers.release_held_steers": (
        "assignment",
        "pending_approval_batch",
        "Held room instructions must match the approved parent, branch, interrupts and turn.",
    ),
    "services.conversation_run_steers.claim_steers_for_model": (
        "assignment",
        "resolve_private_actor _lock_target_run _require_steerable",
        "Recheck the bound requester and room protection before a supplement enters the model.",
    ),
    "services.conversation_run_steers.confirm_applied_steers": (
        "assignment",
        "_require_worker_ownership",
    ),
    "jobs.worker.Worker.run_once": ("dispatch", "claim_batch _run"),
    "jobs.worker.Worker._run": ("dispatch", "JobContext handler"),
    "jobs.service.claim_batch": (
        "dispatch",
        "Claim Job",
        "A lease routes a job but does not authorize its input or output.",
    ),
    # These independently registered handlers cannot consume an internal room conversation.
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
    "services.memory_index.register_jobs": ("personal", "job:INDEX_JOB/_run"),
    "jobs.builtin.register_builtin": (
        "dispatch",
        "job:PROBE/_probe",
        "The worker health probe accepts no room identifiers.",
    ),
}
