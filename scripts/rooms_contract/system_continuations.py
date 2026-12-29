"""Rooms decisions for persisted continuations of a chat run.

Keys identify the function that consumes the stored ID or hands it to another
subsystem. The symbols identify the concrete handoff in the product source.
Both immediate callbacks and their independently scheduled retries are listed.
"""

ENTRIES = {
    "services.team_takeover.takeover": (
        "personal",
        "locked_orphan_lease_missing prepare start_conversation_run",
        "Only a fenced chat run with the private team checkpoint can transfer.",
    ),
    "team.activation.activate": (
        "personal",
        "lock_team resolve inspect_pending admit_chat_execution enqueue_run",
        "Require the original private parent before creating the question turn.",
    ),
    "team.wakeup.queue_reply": (
        "personal",
        "lock_team admit_chat_execution enqueue_stored_run",
        "Resume only the parked independent task bound to this private team.",
    ),
    "services.conversation_run_execution._run_conversation": (
        "assignment",
        "private_callbacks _settle_personal_conversation "
        "deliver_after_run dispatch_next_for_conversation",
        "Use the bound run for room terminal work. Keep personal goal, C1 and C3 "
        "callbacks from acting on room conversations.",
    ),
    "services.conversation_run_execution._settle_personal_conversation": (
        "personal",
        "room_execution settle_terminal_steers reconcile_committed_goal reply_after_run",
        "Room terminal transitions are projected to the assignment before personal callbacks run.",
    ),
    "scheduler.sweep_approvals": ("dispatch", "sweep recover_independent_job_approvals"),
    "approvals.inbox.sweep": ("dispatch", "notify_expiring expire_due expire_due_questions"),
    "approvals.inbox.expire_due": ("dispatch", "_due _expire_one"),
    "approvals.inbox.notify_expiring": (
        "approval",
        "_expiring_requests independent_job_approval_is_current close notify",
        "Recheck the requester's membership and the current assignment/run before a reminder.",
    ),
    "approvals.inbox.decide": (
        "approval",
        "_decides independent_job_approval_is_current decide_room_approval "
        "load_private_conversation _respond",
        "Permit only the bound requester to decide a current room tool approval.",
    ),
    "approvals.inbox._expire_one": (
        "approval",
        "independent_job_approval_is_current _expire_room close _respond claim review_held_steers",
        "Resume only a current assignment with an active requester and rejectable actions. "
        "Otherwise retire the request, close the assignment and clear its waiting inputs.",
    ),
    "approvals.inbox._respond": (
        "personal",
        "require_executable_conversation _waiting args_digest resume_conversation "
        "_answer_protected_chat",
        "Personal decisions use this path after the room-specific branch has returned.",
    ),
    "approvals.inbox._answer_protected_chat": (
        "personal",
        "resume_command submit_ag_ui_run",
        "Only a chat run pinned to the web chat policy is answered with the chat's command.",
    ),
    "approvals.inbox.close": (
        "terminal",
        "mark_followup_review review_held_steers abandon_best_effort",
        "Retire stale approvals without issuing a decision or admitting a new run.",
    ),
    "approvals.independent_visibility.independent_job_approval_is_current": (
        "approval",
        "authorized_independent_approval_ids room_approval_is_current current_job_run",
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
    "approvals.service._tool_source": (
        "approval",
        "origin_run_path chat_approval_source unsupported_run_source",
    ),
    "approvals.service.carry_pending": (
        "approval",
        "_tool_source matches_interrupt with_for_update",
    ),
    "approvals.service.record_pending": (
        "approval",
        "_tool_source carry_pending _inherited recorded_approval_displays",
        "Resolve the original run and bound assignment before persisting its approval.",
    ),
    "approvals.recording.record_interrupted_run_best_effort": (
        "approval",
        "record_interrupted_run",
    ),
    "approvals.recording.record_interrupted_run": (
        "approval",
        "checkpoint_interrupts _record_requests _record_independent_run record_parked_room_run",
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
        "authorized_independent_approval_ids room_approval_notice_link _merge_target",
        "Derive approval provenance from the stored request and check the recipient on write.",
    ),
    "authz.notification_queries._views": (
        "approval",
        "_accessible authorized_independent_approval_ids room_approval_notice_links",
        "Recheck approval target visibility when reading a previously written notification.",
    ),
    "authz.notification_queries.unread_count": (
        "approval",
        "_readable_scope",
        "Revoked room approval notices must not disclose counts.",
    ),
    "approvals.inbox._expire_room": ("approval", "decide_room_approval retire_unresumable"),
    "approvals.room_recording.record_parked_room_run": (
        "approval",
        "room_context_for_run acquire_execution_proof record_room_wait notify_requested",
    ),
    "approvals.room_recording.record_room_wait": (
        "approval",
        "room_checkpoint_interrupts product_wait_policy require_product_connection "
        "check_recorded_tool_approval record_pending RoomQuestionWait",
    ),
    "approvals.room_recording.room_checkpoint_interrupts": (
        "approval",
        "matches_room_run room_execution_preflight_current _paused_cells",
    ),
    "approvals.room_recording._paused_cells": (
        "approval",
        "conversation_checkpointer decode_pending_checkpoint "
        "from_native_connection from_native_news_approval",
    ),
    "approvals.room_recording.room_resume_checkpoint_interrupts": (
        "approval",
        "check_resumed_room_intent _paused_cells",
    ),
    "authz.room_work_audience._require_wait": (
        "approval",
        "room_context_for_approval room_context_for_question member_period_id",
        "Bind a pending wait to the exact requester, member period, request and assignment.",
    ),
    "authz.room_work_audience.require_room_work_audience": (
        "assignment",
        "authorize_room require_room_revocations_clear room_execution_period "
        "_require_wait _require_run_detail",
    ),
    "approvals.room_visibility.authorized_room_approval_ids": (
        "approval",
        "room_context_for_approval",
    ),
    "approvals.room_waits.decide_room_approval": (
        "approval",
        "lock_room_command room_context_for_approval _checked_interrupt "
        "admit_private_delivery mark_followup_review claim",
    ),
    "approvals.room_waits.load_room_resume": (
        "approval",
        "room_context_for_approval _checked_interrupt open_delivery",
    ),
    "approvals.room_questions.answer_room_connection": ("approval", "_answer"),
    "approvals.room_questions.select_room_question_option": ("approval", "_answer"),
    "approvals.room_questions._answer": (
        "approval",
        "lock_room_command room_context_for_question _checked_interrupt _answer_entry "
        "_slot_digest verify_room_answer_decision _require_legacy_wait admit_private_delivery",
    ),
    "approvals.room_questions.load_room_answer": (
        "approval",
        "room_context_for_question _checked_interrupt read_sealed_room_answer _slot_digest "
        "verify_room_answer_decision _require_legacy_wait _answer_entry",
    ),
    "approvals.room_questions.expire_due_questions": ("dispatch", "expire_one_question"),
    "approvals.room_questions.expire_one_question": (
        "terminal",
        "cancel_assignment_approvals review_held_steers",
    ),
    "services.room_work_resume.admit_room_resume": (
        "approval",
        "waiting_room_answer room_parent_admission_policy admit_private_delivery "
        "room_context_for_approval room_context_for_question room_context_for_run "
        "checked_question_answer check_tool_resume_admission read_sealed_room_answer "
        "bind_room_queue_run bind_held_supplements mark_followup_review "
        "post_to_inbox room_job_type enqueue_run",
        "Forward the recorded decision to the same interrupt, assignment and physical parent.",
    ),
    "services.room_work_resume.waiting_room_answer": (
        "approval",
        "load_room_resume load_room_answer _stale",
    ),
    "services.room_work_resume.record_room_resume_input": (
        "approval",
        "inserted_in_transaction get_transaction persist_direct_input",
    ),
    "services.room_work_resume.verify_room_resume_input": (
        "approval",
        "room_parent_admission_policy check_resumed_room_intent admission_policy_for_run",
    ),
    "services.room_assignment_interrupt.park_room_interrupt": (
        "approval",
        "room_context_for_run record_room_wait notify_requested",
    ),
    "authz.notification_queries._readable_scope": ("approval", "readable_room_approval_notices"),
    "authz.room_approval_notifications.readable_room_approval_notices": (
        "approval",
        "authorized_room_approval_ids",
    ),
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
    "services.independent_jobs.accept_independent_job": (
        "personal",
        "owned_run _find_replayed_job _accept_authorized_job",
        "Refuse a room parent even on a replay of a human-started or agent-started job.",
    ),
    "services.independent_jobs._accept_authorized_job": (
        "personal",
        "authorize_independent_target persist_authorized_job",
    ),
    "services.independent_jobs.persist_authorized_job": (
        "personal",
        "create_conversation admit_chat_execution admit_inbox_post",
        "Only an authorized private delegation or a verified main task may write a child job.",
    ),
    "routers.moldy.start_work": (
        "personal",
        "start_task enqueue_run launch_claimed_input",
        "Never submit a room conversation as the source of an independent main task.",
    ),
    "services.moldy_turns.assign": (
        "personal",
        "dispatch enqueue_run launch_claimed_input",
        "Recheck the persisted private main parent and owner before dispatching a waiting turn.",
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
    "services.independent_job_runs.job_run_lineage": (
        "personal",
        "INDEPENDENT_JOB_SOURCE private_scope_predicate job_follow_up_input_scope",
        "C1 starts with a private independent-job conversation and follows its bound descendants.",
    ),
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
        "RoomExecutionContext private_scope_predicate _resume_chain _owed _reply_title "
        "_answer send_reply after_send",
        "Check both endpoints and the resumed run chain before reading an answer.",
    ),
    "conversation_messages.service._reply_title": (
        "personal",
        "message_target lock_steer_conversation",
        "Authorize the sender and recipient before reading the existing answer.",
    ),
    "conversation_messages.service.send_reply": (
        "personal",
        "admit_inbox_post",
        "A refused destination can be marked sent. Verify that no inbox item or steer "
        "was written and no queue was dispatched.",
    ),
    "conversation_runs.inbox.admit_inbox_post": (
        "personal",
        "current_web_ingress_policy admit_input admit_result_notice post_to_inbox",
        "Bind the checked input or result notice to its policy before delivery.",
    ),
    "conversation_runs.inbox.post_to_inbox": (
        "assignment",
        "RoomAssignmentInput record_room_input RoomResumeInput record_room_resume_input "
        "inbox_gate_value require_admitted _record_post pin_admission_guardrails",
    ),
    "conversation_runs.inbox._post_agent_input": (
        "personal",
        "_require_sender _delivered admit_agent_steer enqueue_input_with_result",
        "C1 and C3 must exclude both endpoints before a replay or a fresh inbox write.",
    ),
    "conversation_runs.inbox._require_sender": (
        "personal",
        "ROOM_SOURCE private_scope_predicate _not_found",
        "C1 and C3 cannot send to or from rooms. Room sources need a separately verified "
        "sender, recipient and assignment.",
    ),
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
