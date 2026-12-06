"""Native Room control admission, physical worker version and private answer handoffs."""

HANDOFFS = frozenset(
    {
        "allowed_room_tools",
        "checked_question_answer",
        "check_recorded_tool_approval",
        "check_tool_resume_admission",
        "check_tool_worker_resume",
        "load_run_control_version",
        "apply_room_answer",
        "prepare_room_answer",
        "prepare_room_answer_access",
        "prepare_room_resume_answer",
        "product_wait_policy",
        "read_sealed_room_answer",
        "recheck_locked_clock",
        "require_room_control_capable_workers",
        "require_room_control_workers",
        "require_room_resume",
        "room_job_type",
        "room_parent_admission_policy",
        "verified_control_version",
        "verify_room_graph_command",
        "verify_product_tool_slot",
        "verify_room_answer_decision",
    }
)

ENTRIES = {
    "conversation_runs.jobs._run_binding": (
        "assignment",
        "RoomAssignmentRun input_bound_to_run ADMISSION_METADATA_KEY ROOM_CONTROL_METADATA_KEY",
    ),
    "conversation_runs.room_controls.verified_control_version": (
        "assignment",
        "supports_room_controls INVALID_ADMISSION",
    ),
    "authz.room_execution_provenance._physical": (
        "assignment",
        "RoomAssignmentRun ConversationRun load_only",
    ),
    "authz.room_execution_provenance.load_run_control_version": (
        "assignment",
        "ROOM_CONTROL_METADATA_KEY ADMISSION_METADATA_KEY verified_control_version",
    ),
    "conversation_runs.site.require_room_control_capable_workers": (
        "dispatch",
        "_require_room_workers ROOM_TEXT_CONTROL_JOB",
    ),
    "conversation_runs.site._require_room_workers": (
        "dispatch",
        "_live_worker_types CHAT_JOBS WORKER_INCOMPATIBLE",
    ),
    "conversation_gate.room_text.require_room_control_workers": (
        "dispatch",
        "require_room_control_capable_workers _session_factory",
    ),
    "agent_runtime.runtime_config.AgentConfig.room_controls_enabled": (
        "assignment",
        "room_text_only room_execution control_version supports_room_controls",
    ),
    "agent_runtime.room_clock_approval.recheck_locked_clock": (
        "assignment",
        "AgentToolLink clock_policy_digest is_clock_resource clock_approval_configured "
        "read_room_text_policy room_policy_semantic_digest require_enabled_clock",
    ),
    "agent_runtime.runtime_preparation.prepare_runtime_components_impl": (
        "assignment",
        "room_controls_enabled room_question_runtime_enabled room_ask_user",
    ),
    "agent_runtime.prepared_run_input_builder.build_preparation_inputs": (
        "assignment",
        "room_controls_enabled room_question_runtime_enabled room_ask_user",
    ),
    "conversation_gate.room_model_tools.allowed_room_tools": (
        "assignment",
        "control_version supports_room_controls room_question_runtime_enabled "
        "room_ask_user room_ask_user_with_multiple_choices is_room_clock_tool",
    ),
    "conversation_gate.model_middleware._request": (
        "assignment",
        "allowed_room_tools room_history_tool_texts safe_history_message",
    ),
    "conversation_gate.room_model_tools.room_history_tool_texts": (
        "assignment",
        "require_offered_call ToolMessage INVALID_ADMISSION",
    ),
    "conversation_gate.model_middleware._response": (
        "assignment",
        "require_offered_call _check_blocks safe_message",
    ),
    "conversation_gate.model_middleware._TextHistory.awrap_tool_call": (
        "assignment",
        "allowed_room_tools checked_room_call handler safe_message",
    ),
    "services.room_commands._prepare.write_answer": ("journal", "apply_room_answer"),
    "services.room_answer_access._anchor": (
        "assignment",
        "answer_target require_news_receipt_access load_current_room_message_source "
        "ag_ui_request_digest digest",
    ),
    "services.room_answer_access.prepare_room_answer_access": (
        "assignment",
        "read_room_publication_policy _anchor rollback checked_message_text",
    ),
    "services.room_answer_access.authorize_room_answer": (
        "assignment",
        "_anchor compare_digest room_command_held recheck_room_policy read_room_publication_policy",
    ),
    "services.room_answer_commands.prepare_room_answer": (
        "approval",
        "answer_source compare_digest answer_text_scope require_room_text_workers option_label "
        "check_option_display inspect_room_text connection_answer_fields",
    ),
    "services.room_answer_commands.apply_room_answer": (
        "approval",
        "answer_source compare_digest recheck_room_policy answer_text_scope admitted_room_text "
        "admitted_room_text_digest connection_answer_fields _answer",
    ),
    "approvals.room_questions._require_legacy_wait": (
        "approval",
        "ConversationRun admission_policy_for_run _stale",
    ),
    "approvals.room_questions.read_sealed_room_answer": (
        "approval",
        "room_execution_preflight_current RoomQuestionWait open_delivery",
    ),
    "services.room_answer_proof.verify_room_answer_decision": (
        "approval",
        "RoomCommandReceipt RoomRequest RoomAssignment _slot_digest inserted_in_transaction "
        "read_room_publication_policy room_policy_semantic_digest verify_room_text_digest "
        "answer_text_scope verify_option_receipt require_visible_options verify_connection_answer",
    ),
    "services.room_answer_options.verify_option_receipt": (
        "approval",
        "option_label command_digests compare_digest",
    ),
    "services.room_work_resume.room_parent_admission_policy": (
        "approval",
        "RoomAssignmentRun ConversationRunInput admission_policy_for_input "
        "admission_policy_for_run verified_control_version room_question_runtime_enabled "
        "read_room_publication_policy "
        "room_policy_semantic_digest recheck_policy_dependencies",
    ),
    "services.room_work_resume.prepare_room_resume_answer": (
        "approval",
        "_resume_pair room_resume_checkpoint_interrupts _submitted_slot "
        "room_parent_admission_policy supports_room_controls from_checkpoint",
    ),
    "approvals.room_product_tool_resume.product_wait_policy": (
        "approval",
        "room_execution_preflight_current read_execution_text room_parent_admission_policy "
        "read_room_text_policy "
        "room_clock_policy_allows",
    ),
    "conversation_runs.commands._respond_input": ("approval", "prepare_room_resume_answer"),
    "approvals.room_visibility.pending_room_approval_tool": (
        "approval",
        "room_context_for_approval ApprovalRequest RoomAssignment ConversationRun "
        "product_wait_policy room_checkpoint_interrupts verify_product_tool_slot",
    ),
    "approvals.room_waits._checked_interrupt": (
        "approval",
        "room_checkpoint_interrupts product_wait_policy verify_product_tool_slot",
    ),
    "approvals.room_product_tool_resume.check_recorded_tool_approval": (
        "approval",
        "product_wait_policy _check_native_tool",
    ),
    "approvals.room_product_tool_resume.verify_product_tool_slot": (
        "approval",
        "room_execution_preflight_current _check_review _check_native_tool",
    ),
    "approvals.room_product_tool_resume._check_native_tool": (
        "approval",
        "checked_room_approval_protocol require_run_news_connection check_news_approval_pin "
        "room_policy_semantic_digest read_room_text_policy "
        "recheck_policy_dependencies _require_registered_clock",
    ),
    "approvals.room_product_tool_resume.check_tool_resume_admission": (
        "approval",
        "room_approval_decision_audited _checked_decision verify_product_tool_slot",
    ),
    "approvals.room_product_tool_resume.check_tool_worker_resume": (
        "approval",
        "ApprovalRequest room_approval_decision_audited _checked_decision verify_product_tool_slot",
    ),
    "conversation_runs.commands.prepare_command": (
        "assignment",
        "_respond_input CheckedRoomResume PreparedCommand configure",
    ),
    "conversation_gate.room_resume.CheckedRoomResume.from_checkpoint": (
        "approval",
        "room_execution_preflight_current RoomQuestionWait checked_question_answer "
        "check_tool_worker_resume _signature",
    ),
    "conversation_gate.room_resume.checked_question_answer": (
        "approval",
        "product_question_value checked_room_question_interrupt verify_room_answer_decision",
    ),
    "conversation_gate.room_resume.require_room_resume": (
        "approval",
        "room_resume_signature compare_digest _signature",
    ),
    "conversation_gate.room_resume.verify_room_graph_command": (
        "approval",
        "room_text_only Command require_room_resume",
    ),
    "agent_runtime.langgraph_stream_execution._stream_langgraph_body": (
        "assignment",
        "verify_room_graph_command execution_output_policy",
    ),
    "services.room_work_budget._turn_kind": ("assignment", "has_fresh_supplement"),
    "conversation_gate.room_delivery._recipient_command": ("assignment", "rotation_supplement"),
}

FORWARDED = {
    "conversation_runs.jobs._run_binding": (
        "run.metadata_json.op('->')(ROOM_CONTROL_METADATA_KEY).is_not(None)",
        "assignment_run.run_id == run.id",
    ),
    "agent_runtime.room_call_guard.RoomCallGuard.verify": (
        "recheck_locked_clock(db, self.context, self.policy.tools)",
        "recheck_locked_news(db, self.context, self.policy.tools)",
    ),
    "agent_runtime.lease_dispatch_permit.open_dispatch_permit": (
        "recheck_locked_clock(db, room, policy.tools)",
        "recheck_locked_news(db, room, policy.tools)",
    ),
    "agent_runtime.room_clock_approval.recheck_locked_clock": (
        "Agent.id == room.agent_id",
        "Tool.id == connection.resource_id",
        "room_policy_semantic_digest(policy) != connection.clock_policy_digest",
        "require_enabled_clock(db, room.tenant_id)",
    ),
    "conversation_runs.room_controls.verified_control_version": (
        "not room_text or not isinstance(value, int) or (not supports_room_controls(value))",
    ),
    "authz.room_execution_provenance.load_run_control_version": (
        "verified_control_version(marker, present=present, room_text=surface == 'room_text')",
        "metadata.op('->')(ROOM_CONTROL_METADATA_KEY).is_not(None)",
        "ConversationRun.tenant_id == run.tenant_id",
        "ConversationRun.org_id == run.org_id",
        "ConversationRun.user_id == run.user_id",
        "ConversationRun.conversation_id == run.conversation_id",
        "ConversationRun.agent_id == run.agent_id",
        "versions.keys() != run_ids",
    ),
    "conversation_runs.jobs.enqueue_run": ("context.control_version != binding.control_pin",),
    "conversation_runs.jobs.room_job_type": (
        "verified_control_version(control_version, present=True, room_text=room_text)",
    ),
    "conversation_runs.site.require_room_control_capable_workers": (
        "_require_room_workers(platform, ROOM_TEXT_CONTROL_JOB)",
    ),
    "conversation_runs.site.require_room_text_capable_workers": (
        "_require_room_workers(platform, ROOM_TEXT_RUN_JOB)",
    ),
    "conversation_runs.site._require_room_workers": (
        "required not in types and not set(CHAT_JOBS).isdisjoint(types)",
    ),
    "agent_runtime.runtime_config.AgentConfig.room_controls_enabled": (
        "supports_room_controls(room.control_version)",
    ),
    "conversation_gate.model_middleware._request": (
        "allowed_room_tools(policy, room, request.tools)",
        "room_history_tool_texts(readable, names)",
    ),
    "conversation_gate.room_model_tools.room_history_tool_texts": (
        "require_offered_call(message, names)",
        "pending != (message.name, message.tool_call_id)",
    ),
    "conversation_gate.model_middleware._response": ("require_offered_call(reply, offered)",),
    "conversation_gate.model_middleware._TextHistory.awrap_tool_call": (
        "allowed_room_tools(self.policy, self.room, [request.tool])",
        'result.tool_call_id != call["id"]',
    ),
    "services.room_answer_access._anchor": (
        "load_current_room_message_source(db, tenant_id=actor.tenant_id, org_id=actor.org_id, "
        "room_id=room_id, message_id=target.request.message_id, "
        "assignment_id=target.assignment.id)",
    ),
    "services.room_answer_access.prepare_room_answer_access": (
        "checked_message_text(policy, body, direction='egress')",
    ),
    "services.room_answer_access.authorize_room_answer": (
        "_anchor(db, actor, authz, room_id, command, checked.policy)",
        "hmac.compare_digest(signature, checked.signature)",
        "recheck_room_policy(db, actor.tenant_id, checked.policy)",
    ),
    "services.room_answer_commands.prepare_room_answer": (
        "connection_answer_fields(command.answer, source.interrupt)",
        "compare_digest(command.answer_token, source.slot.token)",
        "option_label(source.slot, command.answer.option_index)",
        "check_option_display(source.slot, source.policy, secrets)",
        "inspect_room_text(scope, source.policy, text)",
    ),
    "services.room_answer_commands.apply_room_answer": (
        "connection_answer_fields(command.answer, source.interrupt)",
        "answer_source(db, actor, authz, room_id, command.assignment_id, command.wait_id)",
        "answer_text_scope(target.wait, target.period_id, target.assignment.attempt_no, "
        "receipt.command_id, receipt.request_digest, "
        "custom_option_text=source.slot.kind in ('option', 'options') and command.answer.kind == 'text')",
        "admitted_room_text(db, scope, prepared.proof)",
    ),
    "services.room_commands._prepare.write_answer": (
        "apply_room_answer(db, actor, authz, room_id, command, answer, receipt)",
    ),
    "approvals.room_questions.read_sealed_room_answer": (
        "(context.question_id, context.run_id, context.assignment_id, context.conversation_id, "
        "context.user_id, context.tenant_id, context.org_id) != (row.id, row.run_id, "
        "row.assignment_id, row.conversation_id, row.target_user_id, row.tenant_id, row.org_id)",
        "open_delivery(db, _identity(row), blob)",
    ),
    "services.room_answer_proof.verify_room_answer_decision": (
        "verify_connection_answer(db, wait, interrupt, receipt, period, decision, context=context)",
        "RoomCommandReceipt.actor_user_id == wait.target_user_id",
        "RoomCommandReceipt.member_period_id == RoomRequest.member_period_id",
        "RoomAssignment.id == wait.assignment_id",
        "RoomAssignment.task_id == wait.task_id",
        "answer_text_scope(wait, period, attempt, receipt.command_id, receipt.request_digest, "
        "custom_option_text=shape.kind in ('option', 'options') and kind == 'text')",
        "verify_option_receipt(wait, shape, receipt, period, decision)",
    ),
    "services.room_answer_options.verify_option_receipt": (
        "label != decision.get('text')",
        "compare_digest(digests.select(receipt.digest_version)[1], receipt.request_digest)",
    ),
    "approvals.room_visibility.pending_room_approval_tool": (
        "RoomAssignment.id == context.assignment_id",
        "ConversationRun.id == context.run_id",
        "ConversationRun.interrupt_id == row.interrupt_id",
        "room_checkpoint_interrupts(db, run, context)",
        "verify_product_tool_slot(db, context, row, slots[0], policy)",
    ),
    "approvals.room_recording.record_room_wait": (
        "require_product_connection(db, room_context, run, interrupts[0], policy)",
        "check_recorded_tool_approval(db, room_context, run.id, interrupts)",
    ),
    "services.conversation_run_owned_start.prepare_owned_start": (
        "bind_configured_room_news(session, run, room, selected_room_news(cfg.tools_config), "
        "recovering=True)",
    ),
    "services.prepared_run_adapter.PreparedRunResolver.__call__": (
        "bind_configured_room_news(db, run, room_context, news)",
    ),
    "approvals.room_waits._checked_interrupt": (
        "product_wait_policy(db, context, run.id)",
        "verify_product_tool_slot(db, context, row, item, policy)",
    ),
    "approvals.room_product_tool_resume.verify_product_tool_slot": (
        "_check_native_tool(db, context, policy, slot, approval.run_id)",
        "approval.room_assignment_id != context.assignment_id",
    ),
    "approvals.room_product_tool_resume._check_native_tool": (
        "require_run_news_connection(db, context, run, selection.credential_id, active=True)",
        "check_news_approval_pin(db, context, run, slot.interrupt_id, call, issue=first_store)",
    ),
    "approvals.room_product_tool_resume.product_wait_policy": (
        "room_execution_preflight_current(db, context)",
        "context.run_id != run_id",
        "RoomAssignment.binding_id == context.binding_id",
        "ConversationRun.conversation_id == context.conversation_id",
    ),
    "approvals.room_product_tool_resume.check_tool_worker_resume": (
        "ApprovalRequest.resumed_run_id == child.id",
        "ApprovalRequest.run_id == parent.id",
        "room_approval_decision_audited(db, context, resumed=approval)",
    ),
    "services.room_work_resume.room_parent_admission_policy": (
        "verified_control_version(metadata.get(ROOM_CONTROL_METADATA_KEY), "
        "present=ROOM_CONTROL_METADATA_KEY in metadata)",
    ),
    "services.room_work_resume.prepare_room_resume_answer": (
        "CheckedRoomResume.from_checkpoint(db, context, child, paused, slot, command, policy)",
    ),
    "conversation_gate.room_resume.CheckedRoomResume.from_checkpoint": (
        "RoomQuestionWait.resumed_run_id == child.id",
        "RoomQuestionWait.run_id == parent.id",
        "RoomQuestionWait.assignment_id == context.assignment_id",
        "checked_question_answer(db, wait, slot, decision, policy, context=context)",
        "check_tool_worker_resume(db, context, child, parent, slot, params, policy)",
        "_signature(context, policy, payload)",
    ),
    "conversation_gate.room_resume.checked_question_answer": (
        "verify_room_answer_decision(db, wait, slot, decision, context=context)",
    ),
    "conversation_gate.room_resume.require_room_resume": (
        "hmac.compare_digest(cfg.room_resume_signature, _signature(context, policy, payload))",
    ),
    "conversation_gate.room_resume.verify_room_graph_command": (
        "require_room_resume(cfg, run_id, graph_input.resume)",
    ),
    "agent_runtime.langgraph_stream_execution._stream_langgraph_body": (
        "verify_room_graph_command(cfg, moldy_source, run_id, actual_input)",
    ),
}
