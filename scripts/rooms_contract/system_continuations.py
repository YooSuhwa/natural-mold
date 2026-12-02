"""Rooms 3-0 decisions for persisted continuations of a chat run.

Keys identify the function that consumes the stored ID or hands it to another
subsystem. The symbols identify the concrete handoff in the baseline source.
Both immediate callbacks and their independently scheduled retries are listed.
"""

ENTRIES = {
    # A successful terminal commit can hand work to several independent consumers.
    "services.conversation_run_execution._run_conversation": (
        "assignment",
        "settle_terminal_steers reconcile_committed_goal reply_after_run "
        "deliver_after_run dispatch_next_for_conversation",
        "Use the bound run for room terminal work. Keep personal goal, C1 and C3 "
        "callbacks from acting on room conversations.",
    ),
    "scheduler.sweep_approvals": ("dispatch", "sweep recover_independent_job_approvals"),
    "approvals.inbox.sweep": ("dispatch", "notify_expiring expire_due"),
    "approvals.inbox.expire_due": ("dispatch", "_due _expire_one"),
    "approvals.inbox.notify_expiring": (
        "approval",
        "_due independent_job_approval_is_current close notify",
        "Recheck the requester's membership and the current assignment/run before a reminder.",
    ),
    "approvals.inbox.decide": (
        "approval",
        "_decides independent_job_approval_is_current load_private_conversation _respond",
        "Permit only the bound requester to decide a current room tool approval.",
    ),
    "approvals.inbox._expire_one": (
        "approval",
        "independent_job_approval_is_current close _respond claim review_held_steers",
        "Resume only a current assignment with an active requester and rejectable actions. "
        "Otherwise retire the request, close the assignment and clear its waiting inputs.",
    ),
    "approvals.inbox._respond": (
        "approval",
        "require_executable_conversation _pending_value args_digest resume_conversation",
        "Bind the reviewed interrupt and arguments to the exact physical run before resuming.",
    ),
    "approvals.inbox.close": (
        "terminal",
        "review_held_steers abandon_best_effort",
        "Retire stale approvals without issuing a decision or admitting a new run.",
    ),
    "approvals.independent_visibility.independent_job_approval_is_current": (
        "approval",
        "authorized_independent_approval_ids current_job_run",
        "Verify the current room assignment through its binding, including when the "
        "requester owns the conversation.",
    ),
    "approvals.independent_visibility.readable_approval": (
        "approval",
        "_has_visible_job authorized_independent_approval_ids",
        "Apply the same room eligibility to the inbox list and its pending count.",
    ),
    "approvals.service.list_for_decider": ("approval", "_mine _of_parent"),
    "approvals.service.pending_count": ("approval", "_mine"),
    "approvals.service._mine": ("approval", "decider_scope readable_approval"),
    "approvals.service.record_pending": (
        "approval",
        "origin_run_path _inherited recorded_approval_displays",
        "Resolve the original run and bound assignment before persisting its approval.",
    ),
    "approvals.recording.record_interrupted_run_best_effort": (
        "approval",
        "record_interrupted_run",
    ),
    "approvals.recording.record_interrupted_run": (
        "approval",
        "checkpoint_interrupts _record_requests _record_independent_run",
        "Bind an interrupt to its assignment before storing or publishing its approval.",
    ),
    "approvals.recording.pause": (
        "approval",
        "_record_requests transition_run lock_active_notice_recipient",
    ),
    "approvals.recording.claim_resume": ("approval", "claim decision_types"),
    "approvals.recording.notify_requested": (
        "approval",
        "notify",
        "Only the currently eligible requester receives a decision link.",
    ),
    "authz.notifications.notify": (
        "approval",
        "authorized_independent_approval_ids _merge_target",
        "Derive approval provenance from the stored request and check the recipient on write.",
    ),
    "authz.notification_queries._views": (
        "approval",
        "_accessible authorized_independent_approval_ids",
        "Recheck approval target visibility when reading a previously written notification.",
    ),
    "authz.notification_queries.unread_count": (
        "approval",
        "_scope",
        "Revoked room approval notices must not disclose counts.",
    ),
    # These generic terminal hooks settle separate schedule, API and workflow waiters.
    "approvals.waiters.persist_completed_outputs": (
        "terminal",
        "settle_in_transaction",
        "Allow output persistence only for the actual owning waiter. A room result belongs "
        "to its assignment.",
    ),
    "approvals.waiters.settle_best_effort": ("terminal", "settle"),
    "approvals.waiters.settle_reclaimed": ("terminal", "settle"),
    "approvals.waiters.settle": (
        "terminal",
        "settle",
        "Do not forward a room result to a personal/API/workflow waiter.",
    ),
    "approvals.waiters.abandon_best_effort": (
        "terminal",
        "abandon",
        "A retired room request ends its own wait without a new run.",
    ),
    "approvals.api_runs.settle_in_transaction": (
        "personal",
        "final_answer _fail",
        "Never copy a room answer into Agent API outputs.",
    ),
    "approvals.api_runs.abandon": ("personal", "still_pending _fail"),
    "approvals.triggers.settle": ("personal", "_end"),
    "approvals.triggers.abandon": ("personal", "still_pending _end"),
    "workflows.tool_waits.settle_in_transaction": (
        "personal",
        "_step_for _answer _record _continue",
        "A room resume must not read a workflow checkpoint or enqueue a workflow continuation.",
    ),
    "workflows.tool_waits.abandon": (
        "personal",
        "_continue",
        "A retired room approval must not requeue a workflow.",
    ),
    "approvals.emergency.stop": (
        "terminal",
        "_cancel_runs _cancel_approvals _cancel_local_tasks abandon_best_effort",
        "An authorized emergency stop may terminate a room run or retire its approval. A "
        "release must not restart the room assignment.",
    ),
    # C1 has a separate lineage (parent, child, task and physical run) and parked jobs.
    "services.independent_jobs.accept_independent_job": (
        "personal",
        "owned_run _find_replayed_job _accept_authorized_job",
        "Refuse a room parent even on a replay of a human-started or agent-started job.",
    ),
    "services.independent_jobs._accept_authorized_job": (
        "personal",
        "authorize_independent_target create_conversation admit_chat_execution admit_inbox_post",
    ),
    "services.independent_job_cancellation.cancel_children_for_parent": (
        "personal",
        "request_job_cancellation",
    ),
    "services.independent_job_cancellation.request_job_cancellation": (
        "personal",
        "current_job_run drop_follow_ups request_cancel_run",
    ),
    "async_tasks.service.start_task": (
        "personal",
        "_parent accept_independent_job enqueue_run",
        "Reject a room parent.",
    ),
    "async_tasks.service.update_task": (
        "personal",
        "get_task current_job_run admit_inbox_post request_cancel_run",
    ),
    "async_tasks.service.cancel_task": ("personal", "get_task request_job_cancellation"),
    "async_tasks.service.after_update": ("personal", "after_cancel dispatch_next_for_conversation"),
    "async_tasks.results.deliver_after_run": ("personal", "deliver_job_result"),
    "async_tasks.results.deliver_job_result": (
        "personal",
        "deliver_result dispatch_next_for_conversation",
    ),
    "async_tasks.results.deliver_result": (
        "personal",
        "_next_result lock_steer_conversation task_answer admit_inbox_post",
        "Check both endpoints before reading the answer or delivering. A result cursor can "
        "advance even when the parent receives no inbox item.",
    ),
    "async_tasks.results.recover_task_results": ("dispatch", "_running_initial_tasks _recover_job"),
    "async_tasks.results._recover_job": ("personal", "_stop_overdue deliver_job_result"),
    "async_tasks.results._stop_overdue": (
        "personal",
        "current_job_run job_run_lineage drop_follow_ups request_cancel_run",
    ),
    "async_tasks.slots.release_after_run": ("personal", "parent_of_run release"),
    "async_tasks.slots.release_parent": ("personal", "release"),
    "async_tasks.slots.release": ("personal", "agent_task_runs waiting_runs announce"),
    "async_tasks.slots.recover_waiting": ("dispatch", "_recover_owner"),
    "async_tasks.slots._recover_owner": (
        "personal",
        "request_cancel_run release_parent announce",
        "A C1 job can be woken when its parent disappears. A room with a missing binding "
        "must never be admitted through that orphan path.",
    ),
    "services.independent_job_notifications.project_job_terminal": (
        "personal",
        "lock_job_for_terminal current_job_run enqueue_independent_completion",
    ),
    "services.independent_job_notifications.recover_independent_job_approvals": (
        "dispatch",
        "reconcile_job_approval",
    ),
    "services.independent_job_notifications.reconcile_job_approval": (
        "personal",
        "job_can_receive current_job_run record_independent_approvals",
    ),
    "approvals.recording.record_independent_approvals": (
        "personal",
        "checkpoint_interrupts record_pending notify_requested",
    ),
    "scheduler_chat_notifications.drain_due_chat_notifications": (
        "dispatch",
        "_due_notice_ids drain_chat_notification_outbox",
    ),
    "services.chat_notification_outbox.drain_chat_notification_outbox": (
        "personal",
        "work_notices_permitted publish_goal_approval resolve_work_destination notify",
        "Resolve C1 and goal notices through their personal destinations. A room requires "
        "a room notification and reader-safe destination.",
    ),
    # C3 requests and replies may be represented by an input, a steer, or its rollover.
    "conversation_messages.service.send": (
        "personal",
        "origin_run message_target admit_inbox_post",
        "Neither the calling conversation nor the requested destination may be a room.",
    ),
    "conversation_messages.service.after_send": ("personal", "dispatch_next_for_conversation"),
    "conversation_messages.service.reply_after_run": ("personal", "reply_for_run"),
    "conversation_messages.service.recover_replies": ("dispatch", "reply_for_run"),
    "conversation_messages.service.reply_for_run": (
        "personal",
        "_resume_chain _owed _answer send_reply after_send",
        "Check both endpoints and the resumed run chain before reading an answer.",
    ),
    "conversation_messages.service.send_reply": (
        "personal",
        "admit_inbox_post",
        "A refused destination can be marked sent. Verify that no inbox item or steer "
        "was written and no queue was dispatched.",
    ),
    # Shared inbox writers must retain the source and verify the sender on replay too.
    "conversation_runs.inbox.admit_inbox_post": (
        "personal",
        "admit_unenforced post_to_inbox",
        "Compatibility admissions cannot authorize a room write that requires protection.",
    ),
    "conversation_runs.inbox.post_to_inbox": (
        "assignment",
        "inbox_gate_value require_admitted _record_post pin_admission_guardrails",
    ),
    "conversation_runs.inbox._post_agent_input": (
        "assignment",
        "_require_sender _delivered admit_agent_steer enqueue_input_with_result",
        "Require the source-specific room binding before returning an earlier receipt or "
        "placing a new steer or queued input.",
    ),
    "conversation_runs.inbox._require_sender": (
        "assignment",
        "private_scope_predicate _not_found",
        "C1 and C3 cannot send to or from rooms. Room sources need a separately verified "
        "sender, recipient and assignment.",
    ),
    # Workflow tools and automatic personal goal follow-ups are closed for rooms.
    "scheduler.resume_workflow_chats": ("dispatch", "resume_finished_chats"),
    "workflows.chat_resume.resume_finished_chats": ("dispatch", "_due resume_one"),
    "workflows.chat_resume.resume_one": (
        "personal",
        "load_private_conversation load_pending_interrupt_tasks resume_conversation",
        "An ended workflow row may not restart a room's hidden conversation.",
    ),
    "services.conversation_goal_worker.capture_new_run": (
        "personal",
        "ordinary_conversation goal_enabled capture_goal_attempt",
    ),
    "services.conversation_goal_worker.recover_goal_attempts": (
        "dispatch",
        "reconcile_committed_goal",
    ),
    "services.conversation_goal_worker.reconcile_committed_goal": (
        "personal",
        "reconcile_goal_run",
    ),
    "services.conversation_goal_worker.reconcile_goal_run": (
        "personal",
        "evaluate_goal_attempt require_queue_executable enqueue_reserved_followup",
    ),
    "services.conversation_goal_worker.enqueue_reserved_followup": (
        "personal",
        "ConversationRunInput",
        "A recovered personal goal cannot enqueue a room turn.",
    ),
    "services.conversation_goal_worker.allow_automatic_start": (
        "personal",
        "verify_goal_followup require_queue_executable block_goal_followup",
    ),
    "services.conversation_goal_worker.automatic_run_can_start": (
        "personal",
        "allow_automatic_start request_cancel_run",
    ),
}
