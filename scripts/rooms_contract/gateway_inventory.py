"""Gateway consumer contracts for private chat and room assignment execution.

The existing test_conversation_gate_boundary registry owns compatibility proof
issuers and first writers. Here we register the remaining points at which a
caller decides a channel, accepts a proof, restores a policy, or binds a reader.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path

ROOM_TEXT_MODELS = frozenset(
    {"RoomMessage", "RoomMessageVersion", "RoomInstructionVersion", "RoomSupplement"}
)

# Standard ui/draft sends, continuations, and pinned retries keep their private
# web policy. A room has a separate first-write owner and recipient projection.
EXPECTED: dict[str, set[str]] = {
    # The private web adapter checks its own path. Room lookup returns room_ingress for every
    # profile.
    "web_input_path": {
        "conversation_gate/metadata:VisibleTitles.for_list",
        "guardrails/pinning:queue_admission_policy",
        "services/ag_ui_read_target:resolve_web_read_policy",
        "services/ag_ui_start:accept_start",
        "services/ag_ui_web_gate:prepare_web_intake",
        "services/ag_ui_web_gate:recheck_web_intake",
        "services/conversation_continuation_gate:_require_unprotected_web_policy",
        "services/conversation_run_queue_persistence:enqueue_input_with_result",
    },
    # The private inbox, preview and encrypted delivery each require their own purpose.
    "GateScope": {
        "conversation_runs/inbox:inbox_gate_value",
        "security/ag_ui_delivery_envelope:_scope",
        "services/ag_ui_web_gate:prepare_web_intake",
        "services/agent_execution_acceptance:_preview_value",
    },
    # A company policy is shared, while the Room ingress/output rollout has its own switch.
    "product_path_integrated": {
        "conversation_gate/ingress:_compatibility_available",
        "conversation_gate/policy:GatePolicy.path_status",
        "conversation_gate/room_text:room_text_commands_available",
        "services/conversation_gate_admin:update",
        "services/conversation_gate_preview:preview",
        "services/conversation_run_queue_persistence:enqueue_input_with_result",
    },
    "path_status": {
        "services/conversation_gate_admin:_view",
        "services/conversation_gate_preview:_result",
    },
    # The inbox, envelope and preview check scope and body. Queue pins verify authenticity.
    "require_admitted": {
        "conversation_runs/inbox:post_to_inbox",
        "security/ag_ui_delivery_envelope:seal_delivery",
        "services/agent_execution_acceptance:accept_owned_execution",
    },
    "validate_proof": {
        "conversation_gate/ingress:require_admitted",
        "guardrails/pinning:pin_admission_guardrails",
    },
    # The private web first writer rechecks publication under lock. Rooms needs its own writer.
    "recheck_web_versions": {
        "services/conversation_run_queue_persistence:enqueue_input_with_result",
    },
    # Private worker capability, input pin restoration and takeover do not establish room
    # membership.
    "require_gate_capable_workers": {
        "services/ag_ui_web_gate:check_new_web_post",
        "services/conversation_gate_admin:_view",
        "services/conversation_gate_admin:update",
        "services/conversation_gate_preview:preview",
    },
    "queue_admission_policy": {
        "services/conversation_run_queue_claim:claim_next_input",
        "services/conversation_run_queue_launch:_launch_claimed_input",
        "services/conversation_run_queue_mutations:require_unprotected_input",
        "services/conversation_run_queue_promotion:promote_pending_input",
        # A recovered room run must restore its own claimed input's current policy.
        "services/conversation_run_recovery:_require_room_recovery_admission",
    },
    "restore_admission_policy": {
        "conversation_runs/jobs:_bound_job_type",
        "guardrails/pinning:admission_policy_for_input",
    },
    "guardrails_for_takeover": {
        "services/conversation_run_recovery:_recover",
    },
    # A private execution pin gates native storage. Each room recipient requires new checks.
    "execution_output_policy": {
        "agent_runtime/langgraph_stream_execution:_stream_langgraph_body",
    },
    "NativeOutputGate": {
        "agent_runtime/langgraph_event_delivery:ProtocolEventDelivery.__init__",
    },
    # Private snapshot and live projection resolve the current viewer. Room readers require
    # separate grants.
    "resolve_web_read_policy": {
        "services/ag_ui_read_target:conversation_output_policy",
        "services/ag_ui_read_target:resolve_read_target",
        "services/ag_ui_snapshot_targets:load_completed_root_targets",
    },
    "current_web_output_policy": {
        "conversation_gate/metadata:VisibleTitles.for_list",
        "services/ag_ui_read:_Reader.check_delivery",
        "services/ag_ui_read_target:resolve_web_read_policy",
    },
    # Private live and snapshot cursors bind identical disclosure grants. A room cursor needs
    # its reader.
    "cursor_scope_for": {
        "services/ag_ui_read_target:resolve_read_target",
        "services/ag_ui_snapshot_targets:load_completed_root_targets",
    },
    "RecipientPublication": {
        "services/ag_ui_read_projection:CommittedProjection.__init__",
    },
    # Actual text is inspected before it is staged, then verified beneath the write lock.
    # Account erasure only clears the author's retained display name.
    "RoomMessage": {
        "services/room_message_commands:apply_message",
        "services/user_service:delete_user",
    },
    "RoomMessageVersion": {"services/room_message_versions:append_message_version"},
    "RoomInstructionVersion": {"services/room_metadata:apply_room_metadata"},
    "RoomSupplement": {
        "services/room_followups:apply_room_followup",
        "services/room_followup_held:bind_held_supplements",
        "services/room_followup_held:mark_linked_held_review",
        "services/room_followup_held:review_abandoned_held",
        "services/room_followup_review:mark_followup_review",
    },
    "RoomTextScope": {
        "conversation_gate/room_instructions:verify_room_instruction",
        "conversation_gate/room_message_source:verify_room_message_version",
        "conversation_gate/room_supplements:verify_room_supplement",
        "services/room_answer_proof:answer_text_scope",
        "services/room_followups:_scope",
        "services/room_message_commands:prepare_message",
        "services/room_metadata:_scope",
    },
    "AdmittedRoomText": {"conversation_gate/room_text:inspect_room_text"},
    "inspect_room_text": {
        "services/room_answer_commands:prepare_room_answer",
        "services/room_followups:prepare_room_followup",
        "services/room_message_commands:prepare_message",
        "services/room_metadata:prepare_room_metadata",
    },
    "admitted_room_text": {
        "services/room_answer_commands:apply_room_answer",
        "services/room_followups:apply_room_followup",
        "services/room_message_commands:apply_message",
        "services/room_message_versions:_verify_admission",
        "services/room_metadata:apply_room_metadata",
    },
    "admitted_room_text_digest": {
        "conversation_gate/room_text:bind_room_message",
        "services/room_answer_commands:apply_room_answer",
        "services/room_followups:apply_room_followup",
        "services/room_message_commands:apply_message",
        "services/room_message_versions:_verify_admission",
        "services/room_metadata:apply_room_metadata",
    },
    "verify_room_text_digest": {
        "conversation_gate/room_instructions:verify_room_instruction",
        "conversation_gate/room_message_source:verify_room_message_version",
        "conversation_gate/room_supplements:verify_room_supplement",
        "services/room_answer_proof:verify_room_answer_decision",
    },
    "verify_room_message_version": {
        "conversation_gate/room_message_source:read_execution_text",
        "services/room_assignment_status_journal:project_initial_room_statuses",
        "services/room_timeline_messages:_admitted_text",
    },
    "_admitted_text": {
        "services/room_timeline_messages:load_current_room_message_source",
        "services/room_timeline_messages:prepare_group_public_posts",
    },
    "_display_text": {
        "services/room_timeline_messages:_current",
        "services/room_timeline_messages:render_group_public_post",
    },
    "prepare_group_public_posts": {
        "services/room_timeline_projection:_take",
        "services/room_timeline_projection:project_common_public_posts",
    },
    "render_group_public_post": {
        "services/room_timeline_projection:_take",
        "services/room_timeline_projection:project_common_public_posts",
    },
    "project_common_public_posts": {"services/room_timeline_fanout:RoomPublicPostFanout._project"},
    "load_current_room_message_source": {
        "services/room_answer_access:_anchor",
        "services/room_reply_anchors:_human",
        "services/room_result_release_access:_anchor",
        "services/room_timeline_messages:_current",
    },
    "public_room_message_slot": {
        "services/office_roster:_pending_requests",
        "services/room_timeline_assignments:project_result",
        "services/room_timeline_work_scope:timeline_work_source",
    },
    "has_public_message_origin": {
        "services/room_message_command_access:authorize_message_command",
        "services/room_timeline_messages:load_current_room_message_source",
    },
    "CheckedReply": {"services/room_reply_anchors:prepare_reply_anchor"},
    "prepare_reply_anchor": {"services/room_commands:submit_room_command"},
    "recheck_reply_anchor": {"services/room_message_command_access:authorize_message_command"},
    "CheckedPublishAccess": {"services/room_result_release_access:prepare_room_publish_access"},
    "prepare_room_publish_access": {"services/room_commands:submit_room_command"},
    "authorize_room_publish": {
        "services/room_commands:_authorize",
        "services/room_result_commands:prepare_room_publish",
        "services/room_result_commands:apply_room_publish",
    },
    "bind_room_message": {"services/room_message_commands:apply_message"},
    "append_message_version": {"services/room_message_commands:apply_message"},
    "room_text_commands_available": {
        "services/room_work_items:_task_items",
        "conversation_gate/room_delivery:check_room_control_input",
        "conversation_gate/room_text:admitted_room_text",
        "conversation_gate/room_text:inspect_room_text",
        "conversation_gate/room_text:read_room_text_policy",
        "services/room_answer_source:answer_source",
        "services/room_authors:_roster_source",
        "services/room_followup_held:_enabled",
        "services/room_followup_steer:room_steer_target",
        "services/room_followups:_delivery",
        "services/room_metadata_reads:room_detail",
        "services/room_progress_dispatcher:notify_room_progress",
        "services/room_progress_dispatcher:recover_room_progresses",
        "services/room_result_recovery:recover_room_results",
        "services/room_timeline_answers:pending_wait_controls",
        "services/room_timeline_assignments:project_assignment",
        "services/room_timeline_assignments:project_result",
        "services/room_timeline_messages:message_capabilities",
        "services/room_timeline_roster_guard:read_room_roster_guard",
        "services/rooms_participants:_approved_name",
        "services/rooms_participants:invite_agent",
        "services/rooms_participants:prepare_agent_label",
    },
    # Existing v4 jobs can drain. All new agent-facing writes require v5 control workers.
    "require_room_text_capable_workers": set(),
    "require_room_control_capable_workers": {
        "conversation_gate/room_text:require_room_control_workers",
        "services/conversation_gate_admin:_view",
        "services/conversation_gate_admin:update",
    },
    "require_room_control_workers": {
        "services/room_automations:fire",
        "services/room_request_routing:_assign_selected",
        "conversation_gate/room_text:require_room_text_workers",
        "services/room_followups:prepare_room_followup",
    },
    "require_room_text_workers": {
        "conversation_gate/room_text:inspect_room_text",
        "services/room_answer_commands:prepare_room_answer",
        "services/room_commands:_prepare",
    },
    "require_room_text_middleware": {
        "agent_runtime/room_text_surface:configure_room_text",
        "conversation_gate/room_delivery:_check_product_agents",
    },
    # The original i72 digest accepts exactly the synthetic fixture. Product inputs and
    # retries restore a keyed receipt for the admitted immutable message revision.
    "room_message_digest": {"conversation_gate/room_message_source:read_execution_text"},
    "read_execution_text": {
        "approvals/room_product_tool_resume:product_wait_policy",
        "conversation_gate/room_delivery:assignment_message_policy",
        "conversation_gate/room_delivery:check_deferred_room_message",
        "conversation_gate/room_delivery:check_room_control_input",
        "conversation_gate/room_delivery:require_admitted_room_message",
        "services/room_result_grade:_public_input_policy",
    },
    "check_room_retry_input": {"services/room_work_commands:_check_retry_source"},
    "check_room_control_input": {
        "conversation_gate/room_delivery:check_room_retry_input",
        "services/room_followups:apply_room_followup",
        "services/room_task_controls:_check_control_source",
    },
    # A semantic pin includes the actual rules and detector. Only a recorded subsequent
    # command may accept an unrelated company settings revision.
    "room_policy_semantic_digest": {
        "services/room_handoffs:checked_handoff",
        "agent_runtime/room_peer_tool:peer_targets",
        "agent_runtime/room_peer_tool:RoomPeerTool.matches",
        "agent_runtime/room_peer_tool:RoomPeerTool.for_config.ask",
        "services/room_peer_reply:_result",
        "services/room_peer_transcript:peer_transcript",
        "services/room_peer_child:current_peer_question",
        "services/room_peer_delegations:admit_peer_question",
        "agent_runtime/room_clock_approval:recheck_locked_clock",
        "agent_runtime/room_clock_approval:room_clock_configs",
        "agent_runtime/room_news_access:_locked_resource",
        "agent_runtime/room_news_connection:_news_count",
        "agent_runtime/room_news_connection:configure_room_news",
        "agent_runtime/room_news_connection:is_room_news_tool",
        "approvals/room_product_tool_resume:_check_native_tool",
        "approvals/room_product_tool_resume:product_wait_policy",
        "conversation_gate/room_delivery:_message_policy",
        "conversation_gate/room_instructions:_approved_version",
        "conversation_gate/room_supplements:read_queued_room_supplements",
        "conversation_gate/room_supplements:read_room_supplement",
        "conversation_gate/room_text:admitted_room_text_digest",
        "conversation_gate/room_text:bind_room_message",
        "services/room_answer_commands:apply_room_answer",
        "services/room_answer_proof:verify_room_answer_decision",
        "services/room_answer_source:answer_source",
        "services/room_connection_answer:verify_connection_answer",
        "services/room_file_access:retained_file_policy",
        "services/room_file_candidates:_save_candidate.validate",
        "services/room_file_publications:_store_publication",
        "services/room_file_publications:_visible_versions",
        "services/room_followup_held:_enabled",
        "services/room_followups:apply_room_followup",
        "services/room_message_commands:apply_message",
        "services/room_message_versions:_verify_admission",
        "services/room_metadata:apply_room_metadata",
        "services/room_progress_projection:checked_room_progress_text",
        "services/room_progress_recovery:recover_room_progress",
        "services/room_result_grade:physical_output_eligible",
        "services/room_result_recovery:recover_room_result",
        "services/room_run_progress_source:load_room_run_progress_source",
        "services/room_timeline_audience:RoomTimelineAudience.batch",
        "services/room_timeline_audience:TimelineViewer.__post_init__",
        "services/room_timeline_scope:timeline_scope",
        "services/room_work_resume:room_parent_admission_policy",
    },
    "read_room_text_policy": {
        "services/room_automations:create",
        "services/room_handoffs:checked_handoff",
        "services/room_peer_child:current_peer_question",
        "agent_runtime/room_clock_approval:recheck_locked_clock",
        "agent_runtime/room_news_access:_locked_resource",
        "approvals/room_product_tool_resume:_check_native_tool",
        "approvals/room_product_tool_resume:product_wait_policy",
        "conversation_gate/room_model_materials:room_materials",
        "conversation_gate/room_model_supplements:room_supplements",
        "services/room_file_candidates:_save_candidate.validate",
        "services/room_file_candidates:_save_candidate.validate_locked",
        "services/room_file_names:rename_file",
        "services/room_file_publications:_store_publication.validate",
        "services/room_file_publications:publish_candidate",
        "services/room_file_publications:register_file",
        "services/room_followup_held:_enabled",
        "services/room_followup_steer:room_steer_target",
        "services/room_followups:prepare_room_followup",
        "services/room_message_commands:prepare_message",
        "services/room_metadata:prepare_room_metadata",
        "services/room_progress_recovery:recover_room_progress",
        "services/room_result_commands:prepare_room_publish",
        "services/room_result_recovery:recover_room_result",
    },
    "recheck_room_policy": {
        "services/room_automations:create",
        "services/room_peer_delegations:admit_peer_question",
        "conversation_gate/room_model_materials:recheck_locked_materials",
        "conversation_gate/room_model_supplements:confirm_supplement_reply",
        "conversation_gate/room_model_supplements:reserve_locked_supplements",
        "conversation_gate/room_text:admitted_room_text",
        "services/room_answer_access:authorize_room_answer",
        "services/room_answer_commands:apply_room_answer",
        "services/room_file_candidates:_save_candidate.validate_locked",
        "services/room_file_publications:_store_publication.validate",
        "services/room_progress_recovery:recover_room_progress",
        "services/room_reply_anchors:recheck_reply_anchor",
        "services/room_result_commands:apply_room_publish",
        "services/room_result_recovery:recover_room_result",
        "services/room_result_release_access:authorize_room_publish",
    },
    "read_room_publication_policy": {
        "agent_runtime/room_peer_tool:peer_targets",
        "agent_runtime/room_peer_tool:RoomPeerTool.for_config.ask",
        "agent_runtime/room_news_access:_candidate",
        "conversation_gate/room_delivery:_message_policy",
        "conversation_gate/room_instructions:_approved_version",
        "conversation_gate/room_run_files:read_room_run_file",
        "conversation_gate/room_run_files:write_room_run_file",
        "conversation_gate/room_supplements:read_room_supplement",
        "conversation_gate/room_text:read_room_text_policy",
        "services/office_appearance:_target",
        "services/office_roster:_pending_requests",
        "services/room_answer_access:authorize_room_answer",
        "services/room_answer_access:prepare_room_answer_access",
        "services/room_answer_proof:verify_room_answer_decision",
        "services/room_answer_source:answer_source",
        "services/room_authors:load_room_authors",
        "services/room_authors:recheck_display_policy",
        "services/room_file_access:retained_file_policy",
        "services/room_file_attribution:published_file_views",
        "services/room_file_publications:_public_views",
        "services/room_file_publications:file_content",
        "services/room_file_publications:list_files",
        "services/room_file_publications:visible_file_ids",
        "services/room_generated_result:_run",
        "services/room_metadata_reads:_policy",
        "services/room_progress_projection:read_approved_room_progress",
        "services/room_reply_anchors:prepare_reply_anchor",
        "services/room_reply_anchors:recheck_reply_anchor",
        "services/room_result_projection:_project_result_source",
        "services/room_result_projection:publishable_result_ids",
        "services/room_result_release_access:authorize_room_publish",
        "services/room_result_release_access:prepare_room_publish_access",
        "services/room_timeline_audience:RoomTimelineAudience.batch",
        "services/room_timeline_scope:timeline_scope",
        "services/room_timeline_work_scope:timeline_work_source",
        "services/room_work_resume:room_parent_admission_policy",
        "services/rooms_participants:agent_candidates",
        "services/rooms_participants:participants",
        "services/rooms_participants:prepare_agent_label",
    },
    # Filename and bytes must pass the same direction-specific inspection. A file
    # reference carries the inspected version and exact content hash into object storage.
    "RoomFileScope": {
        "conversation_gate/room_run_files:read_room_run_file",
        "conversation_gate/room_run_files:write_room_run_file",
        "services/room_file_access:file_scope",
        "services/room_generated_result:_run",
    },
    "InspectedRoomFile": {"conversation_gate/room_files:inspect_room_file"},
    "inspect_room_file": {
        "conversation_gate/room_run_files:read_room_run_file",
        "conversation_gate/room_run_files:write_room_run_file",
        "services/room_file_access:inspect_stored_file",
        "services/room_file_names:rename_file",
        "services/room_file_publications:register_file",
        "services/room_generated_result:_run",
    },
    "require_checked_file": {
        "services/room_file_candidates:_save_candidate.validate",
        "services/room_file_candidates:candidate_content",
        "services/room_file_publications:_store_publication.validate",
        "services/room_file_publications:file_content",
    },
    "stage_file_object": {
        "services/room_file_candidates:_save_candidate",
        "services/room_file_publications:_store_publication",
    },
    "checked_object_bytes": {
        "services/room_file_access:inspect_stored_file",
        "services/room_file_objects:stage_file_object",
    },
    # Check the entire persisted field in the current recipient's direction. Snapshot
    # and stream issue cursors for the same viewer, membership period, and disclosure scope.
    "checked_message_text": {
        "services/room_automations:create",
        "services/room_handoffs:checked_handoff",
        "approvals/room_native_peer:pending_peer_review",
        "services/room_peer_child:peer_execution_text",
        "services/room_peer_reply:_result",
        "services/room_peer_transcript:peer_transcript",
        "services/room_peer_child:current_peer_question",
        "services/room_peer_delegations:admit_peer_question",
        "conversation_gate/checkpoint:ProtectedCheckpointSaver._value",
        "conversation_gate/history_messages:safe_history_message",
        "conversation_gate/model_messages:safe_message",
        "conversation_gate/room_model_tools:checked_room_tool_message",
        "conversation_gate/room_news_fields:checked_room_news_call",
        "conversation_gate/room_plan:checked_plan_call",
        "conversation_gate/room_question_checkpoint:checked_question_channel",
        "conversation_gate/room_question_fields:checked_room_question_args.checked",
        "conversation_gate/stream_text:checked_prefix",
        "services/room_answer_access:prepare_room_answer_access",
        "services/room_answer_options:check_option_display",
        "services/room_answer_source:read_room_answer_slot",
        "services/office_work_record:_run_record",
        "services/room_progress_projection:checked_room_progress_text",
        "services/room_reply_anchors:prepare_reply_anchor",
        "services/room_result_commands:prepare_room_publish",
        "services/room_result_projection:_project_result_source",
        "services/room_result_projection:publishable_result_ids",
        "services/room_result_recovery:recover_room_result",
        "services/room_result_release_access:prepare_room_publish_access",
        "services/room_timeline_messages:_display_text",
    },
    # Only registered controls on the compiled v5 graph can reach the private journal.
    "room_controls_enabled": {
        "agent_runtime/room_peer_tool:configure_room_peers",
        "agent_runtime/room_peer_tool:RoomPeerTool.for_config",
        "agent_runtime/langgraph_stream_execution:_stream_langgraph_body",
        "agent_runtime/langgraph_streaming:stream_agent_response_langgraph",
        "agent_runtime/prepared_run_input_builder:build_preparation_inputs",
        "agent_runtime/room_news_connection:configure_room_news",
        "agent_runtime/room_text_surface:configure_room_text",
        "agent_runtime/runtime_preparation:prepare_runtime_components_impl",
        "conversation_gate/egress:execution_output_policy",
        "services/conversation_run_owned_start:prepare_owned_start",
        "services/conversation_run_recovery:_recover",
        "services/prepared_run_adapter:PreparedRunResolver.__call__",
    },
    "bound_room_controls": {"agent_runtime/langgraph_streaming:stream_agent_response_langgraph"},
    "room_question_bound": {
        "conversation_gate/checkpoint:ProtectedCheckpointSaver.bind_graph",
        "conversation_gate/room_control_protocol:bound_room_controls",
    },
    "clock_checkpoint_enabled": {
        "conversation_gate/checkpoint:ProtectedCheckpointSaver.bind_graph",
        "conversation_gate/room_control_protocol:bound_room_controls",
    },
    "checked_control_call": {
        "conversation_gate/message_tools:checked_message_tool_calls",
        "conversation_gate/native_fields:_state_message",
        "conversation_gate/room_control_protocol:check_control_event",
    },
    "check_control_output": {
        "conversation_gate/native_fields:_state_message",
        "conversation_gate/room_control_protocol:check_control_event",
    },
    "check_state_slots": {"conversation_gate/native_fields:_state"},
    "control_requested": {
        "conversation_gate/native_fields:_project",
    },
    "check_control_event": {"conversation_gate/native_fields:_project"},
    "checked_room_call": {
        "conversation_gate/model_middleware:_TextHistory.awrap_tool_call",
        "conversation_gate/room_control_protocol:checked_control_call",
        "conversation_gate/room_model_tools:checked_room_ai_message",
    },
    "checked_room_tool_message": {
        "conversation_gate/model_messages:safe_message",
        "conversation_gate/room_control_protocol:check_control_output",
    },
    "checked_question_channel": {"conversation_gate/checkpoint:ProtectedCheckpointSaver._value"},
    "checked_clock_channel": {"conversation_gate/checkpoint:ProtectedCheckpointSaver._value"},
    "clock_channel_kind": {
        "conversation_gate/checkpoint:ProtectedCheckpointSaver._value",
        "conversation_gate/checkpoint:ProtectedCheckpointSaver.aput_writes",
    },
    "_clock_dispatch_paths": {
        "conversation_gate/checkpoint:ProtectedCheckpointSaver.aput_writes",
    },
    "checked_room_clock_call": {
        "conversation_gate/room_approval_checkpoint:checked_clock_channel",
        "conversation_gate/room_approval_checkpoint:checked_room_clock_result",
        "conversation_gate/room_model_tools:checked_room_call",
    },
    "checked_room_clock_result": {"conversation_gate/room_model_tools:checked_room_tool_message"},
    "canonical_room_clock_result": {
        "agent_runtime/tool_factory:_build_current_datetime_tool.get_current_datetime",
        "conversation_gate/room_approval_checkpoint:checked_room_clock_result",
    },
    "is_room_clock_rejection": {
        "conversation_gate/room_approval_checkpoint:checked_room_clock_result",
        "conversation_gate/room_control_protocol:check_control_output",
    },
    "checked_room_approval_protocol": {
        "approvals/room_product_tool_resume:_check_native_tool",
        "conversation_gate/room_control_protocol:control_requested",
    },
    "checked_room_approval_payload": {
        "conversation_gate/room_approval_checkpoint:checked_clock_channel",
        "conversation_gate/room_approval_checkpoint:checked_room_approval_protocol",
        "conversation_gate/room_control_protocol:check_state_slots",
    },
    "checked_room_question_args": {
        "conversation_gate/room_control_protocol:control_requested",
        "conversation_gate/room_question_fields:checked_room_question_call",
        "conversation_gate/room_question_fields:checked_room_question_interrupt",
    },
    "checked_room_question_call": {
        "conversation_gate/room_peer_fields:checked_peer_call",
        "conversation_gate/room_model_tools:checked_room_call",
        "conversation_gate/room_question_checkpoint:_send",
    },
    "checked_room_question_interrupt": {
        "conversation_gate/room_control_protocol:check_state_slots",
        "conversation_gate/room_question_checkpoint:checked_question_channel",
        "conversation_gate/room_resume:checked_question_answer",
        "services/room_followup_held:held_followup_pin",
    },
    "authorize_room_answer": {"services/room_commands:_authorize"},
    "read_sealed_room_answer": {
        "approvals/room_questions:load_room_answer",
        "services/room_work_resume:admit_room_resume",
    },
    "verify_room_answer_decision": {
        "approvals/room_questions:_answer",
        "approvals/room_questions:load_room_answer",
        "conversation_gate/room_resume:checked_question_answer",
    },
    "read_room_answer_slot": {
        "services/room_timeline_answers:pending_wait_controls",
    },
    # Supplements enter provider input only after checking their stored receipt, exact
    # assignment and remaining authority on both direct and prepared dispatch.
    "verify_room_supplement": {"conversation_gate/room_supplements:_verify_source"},
    "_verify_source": {
        "conversation_gate/room_supplements:read_room_supplement",
        "conversation_gate/room_supplements:read_queued_room_supplements",
    },
    "read_queued_room_supplements": {"services/room_followup_input:delivery_supplements"},
    "read_room_supplement": {
        "conversation_gate/room_delivery:_supplemented_input",
        "conversation_gate/room_model_supplements:room_supplements",
        "services/room_terminal_supplements:rotation_supplement",
    },
    "compose_room_input_text": {
        "conversation_gate/room_delivery:_supplemented_input",
        "services/room_followup_active:check_queued_followup_size",
    },
    "room_supplements": {"conversation_gate/model_middleware:_RoomTextProvider.awrap_model_call"},
    "confirm_supplement_reply": {
        "conversation_gate/model_middleware:_RoomTextProvider.awrap_model_call"
    },
    "recheck_material_bytes": {
        "agent_runtime/lease_dispatch_permit:open_dispatch_permit",
        "agent_runtime/room_call_guard:RoomCallGuard.verify",
    },
    "recheck_locked_materials": {
        "agent_runtime/lease_dispatch_permit:open_dispatch_permit",
        "agent_runtime/room_call_guard:RoomCallGuard.verify",
    },
    "reserve_locked_supplements": {
        "agent_runtime/lease_dispatch_permit:open_dispatch_permit",
        "agent_runtime/room_call_guard:RoomCallGuard.verify",
    },
    "project_room_event": {
        "services/room_timeline_transport:RoomTimelineTransport._project_batch",
        "services/room_timeline_transport:RoomTimelineTransport._guard_private",
    },
    "for_frame": {
        "services/room_timeline_fanout:RoomPublicPostFanout._project",
        "services/room_timeline_transport:RoomTimelineTransport._project_batch",
        "services/room_timeline_transport:RoomTimelineTransport._stream",
    },
    "room_roster_hint": {
        "services/room_timeline_audience:RoomTimelineAudience.batch",
        "services/room_timeline_transport:RoomTimelineTransport.observe",
    },
    "seal_position": {
        "services/room_read_positions:issue_read_window",
        "services/room_timeline_observation:encode_group",
        "services/room_timeline_snapshot:snapshot_response",
    },
    "open_position": {
        "services/room_read_positions:record_room_read",
        "services/room_timeline_transport:RoomTimelineTransport.snapshot",
        "services/room_timeline_snapshot:snapshot_page",
        "services/room_timeline_transport:RoomTimelineTransport.observe",
    },
    "read_room_result_event": {
        "services/room_timeline_assignments:project_result",
    },
    "load_public_result_reply_source": {
        "services/room_reply_anchors:_sources",
        "services/room_result_projection:resolve_public_result_reply",
    },
    "current_room_result_is_public": {
        "services/room_peer_summary:public_peer_origin",
        "services/room_result_projection:_load_result_source",
        "services/room_result_recovery:recover_room_result",
    },
    "_message_policy": {
        "conversation_gate/room_delivery:assignment_message_policy",
        "conversation_gate/room_delivery:check_deferred_room_message",
        "conversation_gate/room_delivery:check_room_control_input",
        "conversation_gate/room_delivery:require_admitted_room_message",
    },
    "assignment_message_policy": {
        "conversation_gate/room_delivery:_delivery_value",
        "services/room_work_dispatch_denial:settle_queued_dispatch_denial",
    },
    "check_deferred_room_message": {"services/room_work_commands:advance_room_work_command"},
    "require_admitted_room_message": {"services/room_work:admit_room_request"},
    # The assignment inbox carries only IDs. Both first admission and recovery
    # derive their payload and policy from the request and its exact recipient.
    "RoomAssignmentInput": {"services/room_assignment_inbox:deliver_room_input"},
    "record_room_input": {"conversation_runs/inbox:post_to_inbox"},
    "verify_room_input": {
        "guardrails/pinning:queue_admission_policy",
        "services/room_run_admission:issue_room_run_admission",
    },
    "admit_room_input_execution": {"services/conversation_run_queue_claim:claim_next_input"},
    # A resume carries one sealed, finite answer to the same physical interrupt.
    "RoomResumeInput": {"services/room_work_resume:admit_room_resume"},
    "record_room_resume_input": {"conversation_runs/inbox:post_to_inbox"},
    "verify_room_resume_input": {
        "conversation_runs/commands:load_command",
        "guardrails/pinning:queue_admission_policy",
    },
    "admit_room_resume_execution": {"services/room_work_resume:admit_room_resume"},
    "prepare_room_resume_answer": {"conversation_runs/commands:_respond_input"},
    "load_room_resume": {
        "services/room_run_admission:_decided_interrupt",
        "services/room_work_resume:waiting_room_answer",
    },
    "load_room_answer": {
        "services/room_run_admission:_decided_interrupt",
        "services/room_work_resume:waiting_room_answer",
    },
    "waiting_room_answer": {
        "services/room_work_resume:admit_room_resume",
        "services/room_work_dispatch_denial:settle_queued_dispatch_denial",
    },
    # The transaction's room lock must be accompanied by this exact input or wait capability.
    "RoomRunAdmission": {"services/room_run_admission:issue_room_run_admission"},
    "issue_room_run_admission": {"services/agent_execution_acceptance:_admit_room_execution"},
    "_accept_execution": {
        "services/agent_execution_acceptance:_admit_room_execution",
        "services/agent_execution_acceptance:accept_owned_execution",
    },
    "require_room_run_admission": {
        "services/conversation_run_creation:create_run_from_locked_proof"
    },
    # These opens return private commands or requester-only control decisions.
    # Room approval and connection answers bind their own purpose, attempt and interrupt.
    "DeliveryIdentity": {
        "services/room_automation_grants:instruction_identity",
        "services/room_peer_child:current_peer_question",
        "services/room_peer_delegations:admit_peer_question",
        "approvals/room_questions:_identity",
        "approvals/room_waits:_identity",
        "conversation_runs/commands:command_identity",
        "services/ag_ui_deferred_delivery:_prepare",
        "services/ag_ui_deferred_delivery:seal_ag_ui_delivery",
    },
    "open_delivery": {
        "services/room_automations:fire",
        "services/room_peer_child:current_peer_question",
        "approvals/room_questions:read_sealed_room_answer",
        "approvals/room_waits:load_room_resume",
        "conversation_runs/commands:load_command",
        "services/ag_ui_deferred_delivery:_prepare",
    },
    "command_identity": {
        "conversation_runs/commands:load_command",
        "conversation_runs/commands:store_command",
        "services/room_work_resume:admit_room_resume",
    },
}


class _GateReferences(ast.NodeVisitor):
    def __init__(self, tree: ast.Module, module: str) -> None:
        self.aliases = {
            name.asname: name.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            for name in node.names
            if name.asname
        }
        self.module = module
        self.owner: list[str] = []
        self.sites: dict[str, set[str]] = defaultdict(set)
        self.model_aliases: dict[str, str] = {}

    def _record(self, name: str) -> None:
        if name in EXPECTED:
            self.sites[name].add(f"{self.module}:{'.'.join(self.owner) or '<module>'}")

    def _name(self, node: ast.expr) -> str:
        if isinstance(node, ast.Attribute):
            return node.attr
        if isinstance(node, ast.Name):
            return self.model_aliases.get(node.id, self.aliases.get(node.id, node.id))
        return ""

    def visit_FunctionDef(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
    ) -> None:
        self.owner.append(node.name)
        enclosing = self.model_aliases
        self.model_aliases = self.model_aliases.copy()
        self.generic_visit(node)
        self.model_aliases = enclosing
        self.owner.pop()

    visit_AsyncFunctionDef = visit_FunctionDef  # noqa: N815 - ast.NodeVisitor dispatch
    visit_ClassDef = visit_FunctionDef  # noqa: N815 - ast.NodeVisitor dispatch

    def visit_Assign(self, node: ast.Assign) -> None:
        # Queries often give mapped tables a local name, including in UPDATE statements.
        value = self._name(node.value)
        self.generic_visit(node)
        for target in node.targets:
            if isinstance(target, ast.Name):
                if value in ROOM_TEXT_MODELS:
                    self.model_aliases[target.id] = value
                else:
                    self.model_aliases.pop(target.id, None)

    def visit_Call(self, node: ast.Call) -> None:
        # Count constructors (and their named constructor) without type annotations.
        if isinstance(node.func, ast.Attribute) and node.func.attr == "from_context":
            self._record(self._name(node.func.value))
        if self._name(node.func) in {
            "insert",
            "update",
            "bulk_insert_mappings",
            "bulk_update_mappings",
        }:
            target = node.args[0] if node.args else None
            if isinstance(node.func, ast.Attribute) and self._name(node.func.value) == "__table__":
                target = node.func.value
            if isinstance(target, ast.Attribute) and target.attr == "__table__":
                target = target.value
            if target is not None and self._name(target) in ROOM_TEXT_MODELS:
                self._record(self._name(target))
        self._record(self._name(node.func))
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load) and (name := self._name(node)).islower():
            self._record(name)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.ctx, ast.Load) and node.attr.islower():
            self._record(node.attr)
        self.generic_visit(node)


def gate_references(module: str, source: str) -> dict[str, set[str]]:
    tree = ast.parse(source)
    finder = _GateReferences(tree, module)
    finder.visit(tree)
    return dict(finder.sites)


def discover(app: Path) -> dict[str, set[str]]:
    found = {symbol: set() for symbol in EXPECTED}
    for path in app.rglob("*.py"):
        module = path.relative_to(app).with_suffix("").as_posix()
        for symbol, owners in gate_references(module, path.read_text(encoding="utf-8")).items():
            found[symbol].update(owners)
    return found
