"""Authority for posting, binding and spending a requester's supplemental instruction."""

HANDOFFS = frozenset(
    {
        "authorize_room_followup",
        "prepare_room_followup",
        "apply_room_followup",
        "followup_placement",
        "queued_followup_available",
        "room_steer_target",
        "read_room_supplement",
        "read_queued_room_supplements",
        "verify_room_supplement",
        "rotation_supplement",
        "delivery_supplements",
        "has_fresh_supplement",
        "held_followup_pin",
        "bind_held_supplements",
        "held_supplement_ids",
        "room_supplements",
        "reserve_locked_supplements",
        "confirm_supplement_reply",
        "lock_room_dispatch_owner",
        "has_pending_supplements",
        "mark_followup_review",
        "mark_linked_held_review",
        "review_abandoned_held",
        "project_followup_reviews",
        "register_followup_runtime",
        "running_followup_handler",
    }
)

ENTRIES = {
    "services.room_commands._prepare.write_followup": ("journal", "apply_room_followup"),
    "conversation_gate.room_text.RoomTextScope.fields": (
        "assignment",
        "followup_placement followup_target_digest followup_sequence",
    ),
    "conversation_gate.room_text.RoomTextScope._valid_command_fields": (
        "assignment",
        "followup_placement followup_target_digest followup_sequence",
    ),
    "services.room_followups._source": (
        "assignment",
        "RoomAssignment RoomRequest RoomMessage require_room_work_audience "
        "load_room_work_actor require_room_writable assignment_policy_current room_not_found",
    ),
    "services.room_followups.authorize_room_followup": ("assignment", "_source"),
    "services.room_followups._delivery": (
        "assignment",
        "room_text_commands_available RoomMessageVersion RoomWorkCommand "
        "TERMINAL queued_followup_available room_steer_target",
    ),
    "services.room_followups.followup_placement": (
        "assignment",
        "_delivery assignment_policy_current",
    ),
    "services.room_followups._scope": ("assignment", "RoomTextScope next_followup_sequence"),
    "services.room_followups.prepare_room_followup": (
        "assignment",
        "_source _delivery _scope rollback require_room_control_workers "
        "read_room_text_policy inspect_room_text",
    ),
    "services.room_followups.apply_room_followup": (
        "assignment",
        "_source check_room_control_input _delivery _scope admitted_room_text "
        "check_queued_followup_size RoomSupplement admitted_room_text_digest "
        "apply_room_work_command append_event",
    ),
    "services.room_followup_active.queued_followup_available": (
        "assignment",
        "RoomAssignment RoomDelivery RoomAssignmentRun uuid5",
    ),
    "services.room_followup_input.delivery_supplements": (
        "assignment",
        "uuid5 read_queued_room_supplements",
    ),
    "conversation_gate.room_delivery._supplemented_input": (
        "assignment",
        "RoomRequest read_room_supplement delivery_supplements compose_room_input_text "
        "inspect_text",
    ),
    "conversation_gate.room_supplements.verify_room_supplement": (
        "assignment",
        "RoomTextScope steer_target_digest verify_room_text_digest",
    ),
    "conversation_gate.room_supplements.read_room_supplement": (
        "assignment",
        "_sources _verify_source RoomSupplement read_room_publication_policy "
        "room_policy_semantic_digest recheck_policy_dependencies",
    ),
    "conversation_gate.room_supplements._sources": (
        "assignment",
        "RoomSupplement RoomCommandReceipt RoomAssignment RoomRequest RoomMessage outerjoin",
    ),
    "conversation_gate.room_supplements._verify_source": (
        "assignment",
        "verify_room_supplement INVALID_ADMISSION STALE_POLICY",
    ),
    "conversation_gate.room_supplements.read_queued_room_supplements": (
        "assignment",
        "_sources _verify_source RoomSupplement room_policy_semantic_digest order_by",
    ),
    "services.room_terminal_supplements.rotation_supplement": (
        "assignment",
        "read_room_supplement RoomCommandReceipt stale",
    ),
    "services.room_terminal_supplements.has_fresh_supplement": (
        "assignment",
        "RoomSupplement RoomCommandReceipt RoomWorkCommand stale",
    ),
    "services.room_followup_steer.room_steer_target": (
        "assignment",
        "RoomAssignmentRun effective_setting run_feature admission_policy_for_input "
        "admission_policy_for_run read_room_text_policy origin_run running_followup_handler "
        "room_context_for_run held_followup_pin",
    ),
    "services.room_followup_held.held_followup_pin": (
        "approval",
        "_enabled ApprovalRequest RoomQuestionWait room_context_for_approval "
        "room_context_for_question room_checkpoint_interrupts room_wait_kind "
        "product_wait_policy verify_product_tool_slot product_question_value "
        "checked_room_question_interrupt require_product_connection _branch _digests",
    ),
    "services.room_followup_held._digests": ("approval", "digest receipt_digests"),
    "services.room_followup_held.mark_linked_held_review": ("terminal", "RoomSupplement update"),
    "services.room_followup_held.review_abandoned_held": ("terminal", "RoomSupplement update"),
    "services.room_followup_held._human_decision": ("approval", "ApprovalRequest RoomQuestionWait"),
    "services.room_followup_held.bind_held_supplements": (
        "approval",
        "RoomSupplement room_execution_preflight_current inserted_in_transaction _enabled "
        "check_resumed_room_intent _human_decision _branch _digests mark_followup_review update",
    ),
    "services.room_followup_held.held_supplement_ids": (
        "approval",
        "RoomSupplement RoomExecutionContext _enabled check_resumed_room_intent "
        "_human_decision run_news_selection require_run_news_connection _branch",
    ),
    "approvals.room_waits.cancel_assignment_approvals": (
        "terminal",
        "ApprovalRequest RoomQuestionWait review_abandoned_held",
    ),
    "conversation_gate.room_model_supplements.lock_room_dispatch_owner": (
        "dispatch",
        "live_proof covers_conversation require_scope execution_scope "
        "lock_row LockClass run_fence_statement RunOwnershipLost",
    ),
    "conversation_gate.room_model_supplements._eligible": ("assignment", "RoomSupplement select"),
    "conversation_gate.room_model_supplements._verify_held": ("approval", "held_supplement_ids"),
    "conversation_gate.room_model_supplements.has_pending_supplements": (
        "assignment",
        "tenant_session _eligible RoomSupplement",
    ),
    "conversation_gate.room_model_supplements.room_supplements": (
        "assignment",
        "tenant_session _eligible recheck_room_execution read_room_text_policy "
        "_verify_held read_room_supplement HumanMessage _sending",
    ),
    "conversation_gate.room_model_supplements.confirm_supplement_reply": (
        "assignment",
        "tenant_session recheck_room_execution acquire_execution_proof lock_room_dispatch_owner "
        "recheck_room_policy _eligible supplement_reply_digest commit",
    ),
    "conversation_gate.room_model_supplements.reserve_locked_supplements": (
        "assignment",
        "current_run_fence lock_room_dispatch_owner recheck_room_policy _eligible "
        "_verify_held effective_setting flush",
    ),
    "services.room_followup_runtime.register_followup_runtime": (
        "dispatch",
        "current_run_fence lock_run_fence _handler_marker supports_room_controls flush",
    ),
    "services.room_followup_runtime.running_followup_handler": (
        "dispatch",
        "supports_room_controls _handler_marker",
    ),
    "services.room_followup_review.mark_followup_review": (
        "terminal",
        "RoomSupplement update",
    ),
    "services.room_followup_review.project_followup_reviews": (
        "journal",
        "RoomSupplement pending_reviews append_event",
    ),
    "conversation_gate.model_middleware._RoomTextProvider.abefore_agent": (
        "dispatch",
        "_register_receiver",
    ),
    "conversation_gate.model_middleware._RoomTextProvider._register_receiver": (
        "dispatch",
        "current_run_fence tenant_session register_followup_runtime commit",
    ),
    "conversation_gate.model_middleware._RoomTextProvider.aafter_agent": (
        "assignment",
        "AIMessage has_pending_supplements confirm_supplement_reply",
    ),
}

FORWARDED = {
    "services.room_commands._prepare.write_followup": (
        "apply_room_followup(db, actor, authz, room_id, command, instruction, receipt)",
    ),
    "conversation_gate.room_text.RoomTextScope.fields": (
        "fields.update(task=str(self.task_id), attempt=self.attempt_no, "
        "placement=self.followup_placement, source=self.followup_target_digest, "
        "sequence=self.followup_sequence)",
    ),
    "services.room_followups._source": (
        "RoomRequest.requester_user_id == actor.user_id",
        "RoomMessage.author_user_id == actor.user_id",
        "state.period.id != request.member_period_id",
        "state.period.id != post.member_period_id",
        "state.roster.id != attempt.room_agent_id",
        "require_room_writable(state)",
        "assignment_policy_current(db, attempt, state.agent, requester_user_id=actor.user_id)",
    ),
    "services.room_followups.authorize_room_followup": (
        "_source(db, actor, authz, room_id, command, retained=True)",
    ),
    "services.room_followups.followup_placement": (
        "Agent.id == attempt.agent_id",
        "assignment_policy_current(db, attempt, agent, requester_user_id=actor.user_id)",
    ),
    "services.room_followups._scope": (
        "next_followup_sequence(db, attempt)",
        "delivery.steer.scope_fields()['followup_target_digest'] if delivery.steer else None",
    ),
    "services.room_followups.prepare_room_followup": (
        "_source(db, actor, authz, room_id, command, retained=False)",
        "_delivery(db, actor, source.attempt, authz=authz, lock=False)",
        "inspect_room_text(scope, policy, command.text)",
    ),
    "services.room_followups.apply_room_followup": (
        "_delivery(db, actor, attempt, authz=authz, lock=True)",
        "delivery != prepared.delivery",
        "_scope(db, actor, source, command, delivery, prepared.proof.scope.target_id, "
        "receipt.request_digest)",
        "scope != prepared.proof.scope",
        "admitted_room_text(db, scope, prepared.proof)",
        "admitted_room_text_digest(scope, prepared.proof)",
    ),
    "services.room_followup_active.queued_followup_available": (
        "attempt.wait_reason == 'turn'",
        "delivery.delivery_key == str(delivery_id)",
        "delivery.status == 'pending'",
        "RoomAssignmentRun.assignment_id == attempt.id",
    ),
    "services.room_followup_input.delivery_supplements": (
        "delivery.id != uuid5(context.assignment_id, 'initial')",
        "row.source_run_id is not None",
        "read_queued_room_supplements(db, tenant_id=context.tenant_id, org_id=context.org_id, "
        "room_id=context.room_id, assignment_id=context.assignment_id, policy=policy)",
    ),
    "conversation_gate.room_delivery._supplemented_input": (
        "read_room_supplement(db, request=request, task=task, "
        "supplement_id=assignment.supplement_id, policy=policy)",
        "delivery_supplements(db, context, delivery, policy=policy)",
        "await inspect_text(policy, combined) != combined",
    ),
    "conversation_gate.room_supplements.verify_room_supplement": (
        "(receipt.actor_user_id, receipt.member_period_id, receipt.operation) "
        "!= (row.requester_user_id, row.member_period_id, 'room_followup')",
        "steer_target_digest(row)",
        "verify_room_text_digest(scope, text=row.body, policy_version=row.policy_version, "
        "semantic_digest=row.policy_semantic_digest, detector=row.detector_version, "
        "digest=row.body_digest)",
    ),
    "conversation_gate.room_supplements.read_room_supplement": (
        "RoomSupplement.task_id == task.id",
        "_verify_source(row, receipt, source, request, message, protection, "
        "room_policy_semantic_digest(protection))",
    ),
    "conversation_gate.room_supplements._verify_source": (
        "verify_room_supplement(row, receipt, source, request, message)",
        "semantics != row.policy_semantic_digest",
        "policy.detector_version != row.detector_version",
    ),
    "conversation_gate.room_supplements.read_queued_room_supplements": (
        "RoomSupplement.assignment_id == assignment_id",
        "RoomSupplement.tenant_id == tenant_id",
        "_verify_source(row, receipt, source, request, message, policy, semantics)",
    ),
    "services.room_terminal_supplements.rotation_supplement": (
        "command.snapshot.get('effective_supplement_id') != expected",
        "row.assignment_id != previous.id",
        "RoomCommandReceipt.command_id == command.client_request_id",
        "RoomCommandReceipt.member_period_id == row.member_period_id",
    ),
    "services.room_terminal_supplements.has_fresh_supplement": (
        "RoomSupplement.assignment_id == assignment.id",
        "RoomWorkCommand.result_assignment_id == assignment.id",
        "RoomCommandReceipt.actor_user_id == request.requester_user_id",
        "command.snapshot.get('effective_supplement_id') != str(source)",
    ),
    "services.room_followup_steer.room_steer_target": (
        "queued.run_id == link.run_id",
        "link.binding_id == assignment.binding_id",
        "newer.request_run_number > link.request_run_number",
        "policy != admission_policy_for_run(current.metadata_json, actor.tenant_id)",
        "held_followup_pin(db, actor, assignment, current, authz=authz)",
    ),
    "services.room_followup_held.held_followup_pin": (
        "(context.run_id, context.assignment_id, context.binding_id) "
        "!= (run.id, assignment.id, assignment.binding_id)",
        "room_recording.room_checkpoint_interrupts(db, run, context)",
        "checked_room_question_interrupt(policy, value, direction='egress')",
        "require_product_connection(db, context, run, slot, policy)",
        "product_wait_policy(db, context, run.id)",
        "verify_product_tool_slot(db, context, approval, slot, policy)",
        "_digests(actor.tenant_id, run, wait_id, pending[0], branch)",
    ),
    "services.room_followup_held._digests": (
        "receipt_digests(tenant_id, material, prohibit_original=True)",
    ),
    "services.room_followup_held.mark_linked_held_review": (
        "update(RoomSupplement).where(RoomSupplement.placement == 'held', "
        "RoomSupplement.delivery_run_id == delivery_run_id, "
        "RoomSupplement.dispatched_at.is_(None), RoomSupplement.review_required_at.is_(None))",
    ),
    "services.room_followup_held.review_abandoned_held": (
        "update(RoomSupplement).where(RoomSupplement.placement == 'held', "
        "RoomSupplement.assignment_id == assignment_id, RoomSupplement.dispatched_at.is_(None), "
        "RoomSupplement.review_required_at.is_(None), RoomSupplement.delivery_run_id.is_(None))",
    ),
    "services.room_followup_held._human_decision": (
        "ApprovalRequest.decided_by == child.user_id",
        "ApprovalRequest.resumed_run_id == child.id",
        "RoomQuestionWait.target_user_id == child.user_id",
        "RoomQuestionWait.resumed_run_id == child.id",
    ),
    "services.room_followup_held.bind_held_supplements": (
        "RoomSupplement.source_run_id == parent.id",
        "room_execution_preflight_current(db, context)",
        "inserted_in_transaction(db, ConversationRun.__tablename__, child.id)",
        "check_resumed_room_intent(db, child, parent, assignment)",
        "decision[0] != (context.approval_id or context.question_id)",
        "RoomAssignmentRun.run_id == parent.id",
        "RoomAssignmentRun.binding_id == context.binding_id",
        "RoomSupplement.interrupt_set_digest.in_(keyed)",
    ),
    "services.room_followup_held.held_supplement_ids": (
        "RoomSupplement.delivery_run_id == room.run_id",
        "_human_decision(db, child, room.assignment_id)",
        "require_run_news_connection(db, room, parent, selection.credential_id)",
        "RoomSupplement.branch_checkpoint_id == branch",
    ),
    "approvals.room_waits.cancel_assignment_approvals": (
        "review_abandoned_held(db, assignment_id)",
    ),
    "conversation_gate.room_model_supplements.lock_room_dispatch_owner": (
        "fence.run_id != room.run_id",
        "fence.conversation_id != room.conversation_id",
        "proof.require_scope(execution_scope(room))",
        "lock_row(db, proof.cursor, LockClass.RUN, fence.run_id, run_fence_statement(fence))",
        "(run.worker_instance_id, run.owner_generation, run.owner_token) "
        "!= (fence.worker_instance_id, fence.generation, fence.owner_token)",
    ),
    "conversation_gate.room_model_supplements._eligible": (
        "row.member_period_id == room.member_period_id",
        "row.source_run_id == room.run_id",
        "row.delivery_run_id == room.run_id",
    ),
    "conversation_gate.room_model_supplements._verify_held": (
        "waiting.issubset(await held_supplement_ids(db, room))",
    ),
    "conversation_gate.room_model_supplements.room_supplements": (
        "supplement_reply_digest(room.run_id, row.dispatched_model_call_id, ident) "
        "== row.confirmed_reply_digest",
        "row.dispatched_run_id == room.run_id",
        "row.dispatched_model_call_id == call_id",
        "row.confirmed_reply_digest is None",
        "_verify_held(db, room, pending)",
        "read_room_supplement(db, request=request, task=task, supplement_id=row.id, policy=policy)",
        "HumanMessage(content=checked.body)",
    ),
    "conversation_gate.room_model_supplements.confirm_supplement_reply": (
        "send.call_id != call_id",
        "[row.id for row in rows] != [source.id for source in send.sources]",
        "RoomSupplement.dispatched_model_call_id == call_id",
        "supplement_reply_digest(room.run_id, call_id, reply_id)",
    ),
    "conversation_gate.room_model_supplements.reserve_locked_supplements": (
        "lock_room_dispatch_owner(db, room, current_run_fence())",
        "recheck_room_policy(db, room.tenant_id, send.policy)",
        "send.reserved",
        "tuple(map(_Source.from_row, rows)) != send.sources",
        "_verify_held(db, room, rows)",
    ),
    "services.room_followup_runtime.register_followup_runtime": (
        "run_id != fence.run_id",
        "context.conversation_id != fence.conversation_id",
        "(context.tenant_id, context.org_id, context.user_id) != "
        "(fence.tenant.tenant_id, fence.tenant.org_id, fence.tenant.user_id)",
        "lock_run_fence(db, fence)",
    ),
    "conversation_gate.model_middleware._RoomTextProvider.aafter_agent": (
        "last.id == unused[2]",
        "confirm_supplement_reply(self.room, call_id=unused[1].call_id, reply_id=unused[2], "
        "send=unused[1])",
    ),
    "conversation_gate.model_middleware._RoomTextProvider._register_receiver": (
        "(fence.run_id, fence.generation) if fence else (room.run_id, 0)",
        "register_followup_runtime(db, room, room.run_id)",
    ),
    "services.room_followup_review.project_followup_reviews": (
        "item.tenant_id == actor.tenant_id",
        "item.org_id == actor.org_id",
    ),
    "services.room_followup_review.mark_followup_review": (
        "item.assignment_id == assignment_id",
        "item.source_run_id == source_run_id",
        "update(item).where(item.assignment_id == assignment_id, item.placement == placement, "
        "item.source_run_id == source_run_id, item.dispatched_at.is_(None), "
        "item.review_required_at.is_(None), item.delivery_run_id.is_(None))",
    ),
}
