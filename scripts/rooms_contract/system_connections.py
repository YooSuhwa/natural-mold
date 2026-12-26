"""Connect the approved per-user News tool to its physical Room run and native guard slot."""

HANDOFFS = frozenset(
    {
        "bind_configured_room_news",
        "bind_run_news",
        "check_news_approval_pin",
        "recheck_locked_news",
        "require_locked_room_news_selection",
        "build_room_news_tool",
        "require_news_receipt_access",
        "require_room_news_dispatch_approval",
        "configure_room_news",
        "from_native_connection",
        "require_product_connection",
        "require_run_news_connection",
        "require_room_news_selection",
        "selected_room_news",
        "select_room_news",
        "room_news_headers",
    }
)

ENTRIES = {
    "services.room_run_news_selection.bind_configured_room_news": (
        "assignment",
        "run_news_selection private_scope_predicate RoomAssignmentRun bind_run_news",
    ),
    "services.conversation_run_transitions._transition_to_running": (
        "assignment",
        "lock_executable_run automatic_run_can_start supports_room_controls "
        "bind_configured_room_news transition_run",
    ),
    "approvals.room_news_dispatch.check_news_approval_pin": (
        "approval",
        "room_execution_preflight_current run_news_selection room_news_query "
        "receipt_digests _write_once compare_digest",
    ),
    "approvals.room_news_dispatch.require_room_news_dispatch_approval": (
        "approval",
        "current_run_fence acquire_execution_proof lock_run_fence run_news_selection "
        "room_approval_decision_audited check_resumed_room_intent check_news_approval_pin "
        "require_room_news_selection _write_once",
    ),
    "agent_runtime.room_news_access._require_resource": (
        "assignment",
        "current_state _DecidedTools RunCredentialResolver require_resource",
    ),
    "agent_runtime.room_news_access._locked_resource": (
        "assignment",
        "live_proof room_execution_preflight_current execution_scope "
        "read_room_text_policy _candidate _require_resource",
    ),
    "agent_runtime.room_news_access.require_locked_room_news_selection": (
        "assignment",
        "_locked_resource",
    ),
    "agent_runtime.room_news_access.recheck_locked_news": (
        "assignment",
        "RoomNewsSelection require_locked_room_news_selection",
    ),
    "agent_runtime.room_news_connection.RoomNewsTool.for_connection": (
        "assignment",
        "cls invoke _NewsQuery",
    ),
    "agent_runtime.room_news_access._current_context": (
        "assignment",
        "_personal_context room_execution_preflight_current recheck_room_execution "
        "room_context_for_approval room_context_for_question room_not_found",
    ),
    "agent_runtime.room_news_access._candidate": (
        "assignment",
        "AgentToolLink binding_of my_bindings Credential Tool host_allowed "
        "validate_runtime_policy_snapshot tool_risk_from_settings decide news_approval_configured",
    ),
    "agent_runtime.room_news_access._plan_tools": (
        "assignment",
        "_personal_context Principal for_user",
    ),
    "agent_runtime.room_news_access.select_room_news": (
        "assignment",
        "_plan_tools _candidate _require_resource RoomNewsSelection",
    ),
    "agent_runtime.room_news_access.require_room_news_selection": (
        "assignment",
        "_current_context _plan_tools _candidate _require_resource",
    ),
    "agent_runtime.room_news_access.room_news_headers": (
        "assignment",
        "_personal_context recheck_room_execution require_room_news_selection "
        "acquire_execution_proof _locked_resource require_room_news_dispatch_approval "
        "RunCredentialResolver host_allowed reveal",
    ),
    "agent_runtime.room_news_connection.configure_room_news": (
        "assignment",
        "room_controls_enabled room_clock_policy_allows news_approval_configured "
        "select_room_news room_policy_semantic_digest _NewsCapability",
    ),
    "agent_runtime.room_news_connection.selected_room_news": (
        "assignment",
        "is_room_news_config _invalid",
    ),
    "agent_runtime.room_news_connection.is_room_news_tool": (
        "assignment",
        "RoomNewsTool room_policy_semantic_digest selection",
    ),
    "agent_runtime.room_news_connection.is_room_news_config": (
        "assignment",
        "_NewsCapability _NAME",
    ),
    "agent_runtime.room_news_connection.require_news_receipt_access": (
        "approval",
        "RoomQuestionWait room_context_for_question run_news_selection require_run_news_connection",
    ),
    "agent_runtime.room_news_connection.require_run_news_connection": (
        "assignment",
        "run_news_selection RoomAssignmentRun require_room_news_selection",
    ),
    "agent_runtime.room_news_connection._news_count": (
        "assignment",
        "checked_room_news_call tenant_session run_news_selection room_news_headers "
        "room_policy_semantic_digest commit outbound_http_client CredentialDestination "
        "room_news_request execute_request",
    ),
    "agent_runtime.room_news_connection.room_news_request": (
        "assignment",
        "request_call news_definition",
    ),
    "agent_runtime.room_news_connection.build_room_news_tool": (
        "assignment",
        "is_room_news_config RoomNewsTool for_connection attach_tool_ref attach_tool_risk",
    ),
    "agent_runtime.room_news_connection.RoomNewsTool.for_connection.invoke": (
        "assignment",
        "_news_count",
    ),
    "agent_runtime.tool_factory.create_tool_for_runtime": (
        "assignment",
        "is_room_news_config build_room_news_tool",
    ),
    "agent_runtime.room_news_connection.bind_run_news": (
        "assignment",
        "run_news_selection _invalid metadata_json",
    ),
    "agent_runtime.room_resource_connections.capture_room_tool_connection": (
        "assignment",
        "is_room_news_config UUID",
    ),
    "agent_runtime.room_resource_connections.recheck_resource_connections": (
        "assignment",
        "RoomExecutionContext RoomNewsSelection require_room_news_selection",
    ),
    "approvals.room_native_connection.from_native_connection": (
        "approval",
        "RoomNativeConnection checked_room_connection_slot Interrupt",
    ),
    "approvals.room_native_connection.require_product_connection": (
        "approval",
        "room_execution_preflight_current product_connection from_native_connection "
        "require_run_news_connection",
    ),
    "conversation_gate.room_connection_checkpoint.room_news_bound": (
        "approval",
        "room_news_credential_id room_news_tool_id ConnectionGuardMiddleware RoomNewsBinding",
    ),
    "conversation_gate.room_connection_checkpoint.checked_room_connection_slot": (
        "approval",
        "checked_room_connection_payload Interrupt from_ns _invalid",
    ),
    "services.room_connection_answer.verify_connection_answer": (
        "approval",
        "RoomConnectionAnswer command_digests compare_digest ConversationRun "
        "require_product_connection _response",
    ),
}

FORWARDED = {
    "services.room_run_news_selection.bind_configured_room_news": (
        "run.id != context.run_id",
        "recovering and run_news_selection(run) != selection",
        "ConversationRun.id == run.parent_run_id",
        "RoomAssignmentRun.binding_id == context.binding_id",
        "private_scope_predicate(ConversationRun, context)",
        "parent is None or run_news_selection(parent) != selection",
        "bind_run_news(run, selection)",
    ),
    "services.conversation_run_transitions._transition_to_running": (
        "bind_configured_room_news(session, run, target.conversation.context, room_news)",
    ),
    "approvals.room_news_dispatch.check_news_approval_pin": (
        "context.run_id != run.id or context.access != 'execute'",
        "receipt_digests(context.tenant_id, canonical, prohibit_original=True)",
        "_write_once(db, run.id, _APPROVAL, digest)",
    ),
    "approvals.room_news_dispatch.require_room_news_dispatch_approval": (
        "(fence.run_id, fence.conversation_id) != (context.run_id, context.conversation_id)",
        "RoomAssignment.binding_id == context.binding_id",
        "ApprovalRequest.resumed_run_id == child.id",
        "room_approval_decision_audited(db, context, resumed=approval)",
        "check_resumed_room_intent(db, child, parent, assignment)",
        "check_news_approval_pin(db, context, parent, approval.interrupt_id, call, issue=False)",
        "_write_once(db, child.id, _DISPATCH, approved_digest)",
    ),
    "agent_runtime.room_news_access._require_resource": (
        "memo.savepoint != state.savepoint_generation",
        "resolver.require_resource(tool, 'tool', room_not_found())",
    ),
    "agent_runtime.room_news_access._locked_resource": (
        "proof.require_scope(execution_scope(context))",
        "room_policy_semantic_digest(current) != policy_digest",
        "_candidate(db, context, tool_id=selection.tool_id, credential_id=selection.credential_id, "
        "active=active, locking=True)",
    ),
    "agent_runtime.room_news_access.recheck_locked_news": (
        "require_locked_room_news_selection(db, context, RoomNewsSelection(tool.resource_id, "
        "tool.credential_id), policy_digest=tool.news_policy_digest)",
    ),
    "agent_runtime.room_news_access._current_context": ("fresh != context",),
    "agent_runtime.room_news_access._candidate": (
        "binding_of('tool', tool_id) & my_bindings(context)",
        "private_scope_predicate(Credential, context)",
        "Credential.id == credential_id",
        "Credential.status.in_(('active',) if active else ('active', 'expired'))",
        "not host_allowed(NEWS_HOST, hosts)",
    ),
    "agent_runtime.room_news_access._plan_tools": (
        "plan.subject.principal != Principal.for_user(context)",
        "plan.subject.account_user_id != context.user_id",
    ),
    "agent_runtime.room_news_access.select_room_news": (
        "_candidate(db, context, tool_id=tools[0])",
        "RoomNewsSelection(tool.id, credential_id)",
    ),
    "agent_runtime.room_news_access.require_room_news_selection": (
        "_current_context(db, context)",
        "_plan_tools(plan, context) != [selection.tool_id]",
        "_candidate(db, context, tool_id=selection.tool_id, credential_id=selection.credential_id, "
        "active=active)",
        "_require_resource(db, context, found[0], selection, plan)",
    ),
    "agent_runtime.room_news_access.room_news_headers": (
        "require_room_news_selection(db, context, selection, active=True)",
        "acquire_execution_proof(db, context)",
        "_locked_resource(db, context, selection, policy_digest=policy_digest, active=True)",
        "require_room_news_dispatch_approval(db, context, query, call_id)",
        "resolved.credential_id != selection.credential_id",
        "resolved.credential_subject_id != context.user_id",
        "host_allowed(NEWS_HOST, resolved.allowed_hosts)",
    ),
    "agent_runtime.room_news_connection.configure_room_news": (
        "context.credential_subject_user_id != context.user_id",
        "select_room_news(db, cfg.access_plan, context)",
        "_NewsCapability(context, policy, selection.tool_id, selection.credential_id, profile_id)",
        "room_policy_semantic_digest(policy)",
    ),
    "agent_runtime.room_news_connection.is_room_news_tool": (
        "selection.context == room",
        "room_policy_semantic_digest(selection.policy) == room_policy_semantic_digest(policy)",
    ),
    "agent_runtime.room_news_connection.is_room_news_config": (
        "config.get('tool_id') == str(handle.tool_id)",
        "config.get('credential_id') == str(handle.credential_id)",
    ),
    "agent_runtime.room_news_connection.require_news_receipt_access": (
        "RoomQuestionWait.target_user_id == actor.user_id",
        "require_run_news_connection(db, context, run, selection.credential_id)",
    ),
    "agent_runtime.room_news_connection.require_run_news_connection": (
        "selection.credential_id != credential_id",
        "RoomAssignmentRun.binding_id == context.binding_id",
        "ConversationRun.id == context.run_id",
        "parent != run.id",
        "require_room_news_selection(db, context, selection, active=active)",
    ),
    "agent_runtime.room_news_connection._news_count": (
        "checked_room_news_call(capability.policy, call, direction='egress')",
        "run_news_selection(run) != selection",
        "room_news_headers(db, context, selection, query=query, call_id=call_id, "
        "policy_digest=room_policy_semantic_digest(capability.policy))",
    ),
    "agent_runtime.room_news_connection.RoomNewsTool.for_connection.invoke": (
        "_news_count(selection, query, tool_call_id)",
    ),
    "agent_runtime.tool_factory.create_tool_for_runtime": ("build_room_news_tool(tool_config)",),
    "agent_runtime.room_news_connection.bind_run_news": (
        "original is not None and original != selection",
    ),
    "agent_runtime.room_resource_connections.capture_room_tool_connection": (
        "config['room_news_policy_digest'] if is_room_news_config(config) else None",
    ),
    "conversation_gate.room_connection_checkpoint.checked_room_connection_slot": (
        "checked_room_connection_payload(policy, slot.value, credential_id=credential_id)",
        "Interrupt.from_ns(None, namespace).id != payload['auth_request_id']",
        "Interrupt.from_ns(None, namespace).id == slot.id",
    ),
    "agent_runtime.room_resource_connections.recheck_resource_connections": (
        "require_room_news_selection(db, ctx, RoomNewsSelection(entry.resource_id, "
        "entry.credential_id), plan=plan)",
    ),
    "approvals.room_native_connection.require_product_connection": (
        "room_execution_preflight_current(db, context)",
        "policy.tenant_id != context.tenant_id",
        "from_native_connection(cell.interrupt_id, cell.payload, cell.namespace, native, "
        "task_id=cell.task_id, policy=policy)",
        "require_run_news_connection(db, context, run, cell.credential_id)",
    ),
    "conversation_gate.room_connection_checkpoint.room_news_bound": (
        "target.resource_id != str(tool_id)",
        "target.credential_id != str(credential_id)",
        "guard_policy.actor_user_id != str(context.user_id)",
        "target.account_user_id != str(context.credential_subject_user_id)",
    ),
    "services.room_connection_answer.verify_connection_answer": (
        "wait.interrupt_id != interrupt.interrupt_id",
        "command_digests(context, room_id=wait.room_id, command_id=receipt.command_id, "
        "operation='room_answer', payload=payload, member_period_id=period)",
        "compare_digest(receipt.request_digest, signed.select(receipt.digest_version)[1])",
        "require_product_connection(db, context, parent, interrupt, policy)",
    ),
}
