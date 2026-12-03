"""R18 decisions at runtime boundaries that need no source literal on today's code.

Keys are production module paths, qualified functions and Python AST fragments. The
source inventory checks their continued presence alongside discovered comparisons.
Values specify the required behavior when a room assignment reaches the boundary.
"""

SWITCHES: dict[tuple[str, str], dict[str, str]] = {
    ("services/audit_service.py", "record_event"): {
        "conversation = target_id if target_type == 'conversation' "
        "else execution_conversation_id": (
            "Classify a tool event using the trusted invocation's conversation if no run is known."
        ),
        "target_type = ROOM_EXECUTION_TARGET": (
            "Mark physical room events when they are written so deleting the run "
            "cannot reveal its identifiers in personal activity."
        ),
    },
    ("services/audit_service.py", "list_events"): {
        "stmt = stmt.where(AuditEvent.target_type != ROOM_EXECUTION_TARGET, *conditions)": (
            "Exclude room execution evidence before applying activity pagination and filters."
        ),
    },
    ("credentials/service.py", "write_audit_log"): {
        "event.target_type == audit_service.ROOM_EXECUTION_TARGET": (
            "Classify both credential audit entries from the same persisted room evidence."
        ),
        "source = audit_service.ROOM_EXECUTION_TARGET": (
            "Keep the internal classification on the credential-specific event."
        ),
    },
    ("credentials/service.py", "list_audit_logs"): {
        "CredentialAuditLog.source != audit_service.ROOM_EXECUTION_TARGET": (
            "Exclude internal Room execution before limiting credential audit history."
        ),
    },
    ("services/room_run_admission.py", "_decided_interrupt"): {
        "not await room_approval_decision_audited(db, context)": (
            "Require the original requester's recorded decision on this approval before resuming."
        ),
        "receipt is None or receipt[0].run_id != context.run_id": (
            "Reject a missing decision or a receipt from a different interrupted run."
        ),
    },
    ("services/room_work_budget.py", "_turn_kind"): {
        "return 'resume'": "A verified decision resumes its parent without changing the streak.",
        "return 'automatic'": "A repeat attempt reuses a message and counts as automatic.",
        "assignment.attempt_no > 1": (
            "A new attempt reuses its original message and counts toward the automatic streak."
        ),
        "'continuation' if request.initial_input_consumed else 'requester'": (
            "Only the first direct target consuming the human message resets the shared streak."
        ),
    },
    ("services/room_work_budget.py", "reserve_room_run_budget"): {
        "turn_kind=kind": (
            "Store the verified turn kind with the physical run used by future budget checks."
        ),
        "request.initial_input_consumed = True": (
            "Persist human input consumption with the corresponding physical run."
        ),
        "request.auto_run_streak = 0": (
            "Reset the automatic count only when a new human input starts its first run."
        ),
        "kind == 'automatic'": (
            "Check the shared automatic-turn budget before assigning a physical run number."
        ),
        "request.auto_run_streak += 1": (
            "Charge repeat attempts. An approval resume or sibling direct assignment "
            "keeps the existing count."
        ),
    },
    ("services/conversation_run_owned_start.py", "prepare_owned_start"): {
        "transition = partial(_transition_to_running, require_owner_fence=True)": (
            "Fence the worker generation before the resumed Room approval can execute its tool."
        ),
    },
    ("conversation_runs/jobs.py", "_bound_job_type"): {
        "return room_job_type(row.admission_detector_version)": (
            "Send the hidden conversation only to a worker that understands the persisted "
            "Room admission and detector revision."
        ),
        "policy is None or policy != run_policy": (
            "Require the saved Room input and run to agree even when inspection was off."
        ),
    },
    ("services/conversation_agent_context.py", "resolve_agent_context"): {
        "stream_attr('with_user_display_name_context')(effective_prompt, user)": (
            "Skip the private account display-name prompt on room starts and resumes."
        ),
        "archive_days = 0": (
            "Set the room's effective archive days to zero even when the organization "
            "retains history."
        ),
        "specs_for_agent(db, context, agent.id)": "Do not bind workflow chat tools for a room.",
        "live_tool_grants(db, conversation_id)": (
            "Never reload a hidden conversation's tool grants into a room assignment."
        ),
        "include_subagents and (not cfg.independent_job)": (
            "Require room parent and child authority, budget and protected tool support "
            "before delegation."
        ),
    },
    ("agent_runtime/runtime/memory_context.py", "_user_memory_context_in"): {
        "allowed_scopes_for(cfg.run_path, policy.allowed_scopes)": (
            "Give room starts and resumes no private read scopes before loading profiles or recall."
        ),
        "cfg.memory_search_scopes = None": (
            "Discard inherited private search scopes before the room path returns."
        ),
        "cfg.memory_recall_block = None": (
            "Drop any private recall block from an earlier configuration."
        ),
        "cfg.recalled_memories = None": (
            "Emit no evidence of previously recalled personal memory on a room run."
        ),
    },
    ("agent_runtime/runtime/memory_context.py", "load_memory_context_in"): {
        "render_shared_memo_prompt(await load_shared_memo(cfg, db))": (
            "Allow the enabled agent-owned shared memo as read-only reference under governance."
        ),
    },
    ("agent_runtime/runtime/memory_context.py", "memory_write_policy_in"): {
        "isinstance(cfg, OrganizationChatConfig) and (not cfg.memory_writes_allowed)": (
            "Return the off write policy for rooms regardless of the caller's personal settings."
        ),
    },
    ("agent_runtime/runtime_preparation.py", "prepare_runtime_components_impl"): {
        "room_guard = RoomCallGuard.for_config(cfg)": (
            "Install the assignment's model and tool checks on the direct root before "
            "binding candidates."
        ),
        "cfg.user_id is not None and memory_write_policy != 'off'": (
            "Attach neither private memory writes nor shared memo proposal tools to room runs."
        ),
        "cfg.memory_search_scopes is not None": (
            "Room model calls must have no private search_memory tool."
        ),
        "MemoryRecallMiddleware(cfg.memory_recall_block)": (
            "Install no personal recall middleware on room model calls."
        ),
        "not governed and memory_access(cfg.run_path).memo_mount": (
            "Allow a configured owner memo read-only in legacy/shadow; governed rooms "
            "use opted-in reference text."
        ),
        "workflow_tools_for_run(cfg, run_id)": "The room tool list contains no workflow chat tool.",
    },
    ("agent_runtime/prepared_run_input_builder.py", "_freeze_agents_md"): {
        "not cfg.agent_id or memo_governed()": (
            "Freeze only the permitted read-only legacy memo; governed leases use the "
            "opted-in prompt."
        ),
    },
    ("agent_runtime/prepared_run_input_builder.py", "build_preparation_inputs"): {
        "interactive = not (trigger or cfg.independent_job)": (
            "Keep direct assignments interactive and withhold question tools until their "
            "room checks pass."
        ),
        "allow_children = not (cfg.goal_followup or cfg.independent_job)": (
            "A prepared room run needs checked parent, child, tool, output and budget "
            "before launching children."
        ),
        "MemoryRecallMiddleware(cfg.memory_recall_block)": (
            "A prepared room lease must carry no personal recall into the root model call."
        ),
    },
    ("agent_runtime/deep_agent_factory.py", "build_agent_impl"): {
        "compatible_subagents = guard_room_children(compatible_middleware, compatible_subagents)": (
            "Attach the current room authority to every delegated child in the direct compiler."
        ),
        "compatible_middleware = text_model_stack(compatible_middleware, "
        "conversation_gate, guard)": (
            "Protected text runs install the model stack that removes tools and "
            "automatic summarization."
        ),
    },
    ("agent_runtime/runtime/models.py", "_model_constructor_params"): {
        "params['allow_env_fallback'] = False": (
            "Use the verified room model credential even when a vendor SDK has a host API key."
        ),
    },
    ("agent_runtime/lease_dispatch_permit.py", "open_dispatch_permit"): {
        "fence is None or (fence.run_id, fence.conversation_id) != "
        "(binding.run_id, binding.conversation_id)": (
            "Refuse prepared dispatch unless the live worker owns this physical run and thread."
        ),
        "await lock_run_fence(db, fence)": (
            "Lock the current generation before opening the prepared dispatch permit."
        ),
        "prepared_room_actor_policy(lease, kind=kind, descriptor_id=descriptor_id)": (
            "Reauthorize the captured actor for the actual prepared dispatch descriptor "
            "before dispatch."
        ),
    },
    ("agent_runtime/lease_bound_tool.py", "LeaseBoundToolMiddleware.awrap_tool_call"): {
        "await self._room_receipts.awrap_tool_call(request, handler)": (
            "Record and replay prepared Room tool effects through the physical worker receipt."
        ),
    },
    ("agent_runtime/recovery_tool_middleware.py", "RecoveryToolMiddleware.awrap_tool_call"): {
        "request.tool is ask_user and request.tool_call.get('name') == ask_user.name": (
            "Only the application question tool can use the durable Room wait as its receipt."
        ),
        "RoomAssignmentRun.run_id == fence.run_id": (
            "Find the question's Room assignment using the current worker's run."
        ),
        "RoomAssignmentRun.conversation_id == fence.conversation_id": (
            "Keep the assignment in the conversation whose worker generation was locked."
        ),
        "room_run is not None": (
            "Use a Room question wait only when the current physical assignment exists."
        ),
    },
    (
        "agent_runtime/prepared_task_middleware.py",
        "PreparedTaskDispatchMiddleware._dispatch.execute",
    ): {
        "await RecoveryToolMiddleware().awrap_tool_call(admitted, launch)": (
            "Use the room tool receipt for the admitted child launch to prevent duplicate effects."
        ),
    },
    ("services/prepared_run_state.py", "mark_prepared_running.mark"): {
        "claim_run_owner(run, worker_instance_id)": (
            "Register the owning worker generation when a prepared Room run starts."
        ),
    },
    ("agent_runtime/skill_executor.py", "_create_skill_execute_tool.dispatch"): {
        "ctx.requires_sandbox and (not sandboxed)": (
            "Deny room skill execution if the required sandbox is unavailable, including "
            "for child actors."
        ),
    },
    ("services/prepared_run_adapter.py", "PreparedRunResolver.__call__"): {
        "self._memory.context(cfg, db)": (
            "Apply room private-memory exclusions during prepared resolution, including "
            "resumed leases."
        ),
    },
    ("services/run_feature_settings.py", "configure_run_steering"): {
        "cfg.steer_store = None": (
            "Clear inherited private delivery stores even on runs without a captured "
            "feature snapshot."
        ),
    },
    ("agent_runtime/runtime_agent_preparation.py", "_prepare_agent"): {
        "include_ask_user=not is_trigger_mode": (
            "Use chat execution semantics; expose ask_user only after room question and "
            "response checks pass."
        ),
        "chat_archive_build(components.backend, writes_enabled=False, retention_days=0)": (
            "Enter the archive setup with retention zero so no fallback can write "
            "unbounded history."
        ),
    },
    ("agent_runtime/archive_summarization.py", "chat_archive_build"): {
        "backend.archive_days = retention_days if writes_enabled else 0": (
            "Keep zero effective days on the room backend even with organization archive "
            "writes enabled."
        ),
    },
    ("agent_runtime/runtime_subagent_normalization.py", "_with_actor_summarization"): {
        "isinstance(backend, ScopedOffloadBackend) and backend.archive_days is not None": (
            "Use a no-archive child summarizer for normal room runs with zero retention."
        ),
    },
    ("agent_runtime/prepared_run_compile.py", "compile_root"): {
        "private_chat_summarizer(model, backend)": (
            "Use the lease root's no-archive summarizer for room starts and resumes."
        ),
    },
    ("agent_runtime/prepared_child_stack.py", "prepared_child_spec"): {
        "private_chat_summarizer if private_summary_history else create_summarization_middleware": (
            "Every permitted room child uses the no-archive lease summarizer, including "
            "general-purpose."
        ),
    },
    ("approvals/tool_modes.py", "plan_for"): {
        "grants=frozenset(cfg.tool_grants)": (
            "Retain the chat approval plan with an empty room conversation-grant set."
        ),
    },
    ("models/approval_request.py", "<module>"): {
        "_in('source', APPROVAL_SOURCES)": (
            "Record a bound Room approval under the room inbox category while the physical run "
            "remains CHAT."
        ),
    },
    ("models/approval_request.py", "ApprovalRequest"): {
        "CheckConstraint(SOURCE_CHECK, name='ck_approval_requests_source')": (
            "Keep the database source constraint in force for approval rows on room assignments."
        ),
    },
    ("routers/tool_approval.py", "create_tool_grant"): {
        "tool_grants.grant(db, context, conversation, body.tool, agent=agent, company=company)": (
            "Reject creation of a conversation-lifetime tool grant on a hidden room conversation."
        ),
    },
    ("services/mcp_apps_service.py", "call_bound_tool"): {
        "call_mcp_tool_once(transport=context.server.transport, url=context.server.url, "
        "headers=auth.headers, tool_name=tool.name, arguments=arguments)": (
            "Never execute a room member's widget call with the original requester's MCP "
            "credentials."
        ),
    },
    ("authz/agent_delegations.py", "delegation_request"): {
        "condition_context={'allowed_sources': list(RUN_SOURCES)} if mcp else None": (
            "Use CHAT for room MCP delegation and keep existing conditional grant tuples valid."
        ),
    },
    ("authz/runtime_access_planner.py", "RuntimeAccessPlanner._assess"): {
        "require_runnable_agent(agent, self.context, self.identity, self.authz)": (
            "Require the initiating user's agent permission as well as the current room assignment."
        ),
        "agent.model is not None and self.authz.enforces('llm_model')": (
            "Keep model governance in addition to room reauthorization before every model call."
        ),
    },
    ("conversation_gate/model_middleware.py", "_request"): {
        "request.override(messages=messages, system_message=system, tools=[], tool_choice=None)": (
            "Protected room text requests send checked messages and zero model tools."
        ),
    },
    ("conversation_gate/model_middleware.py", "text_model_stack"): {
        "middleware_name(item) != SUMMARIZATION_MIDDLEWARE_NAME": (
            "Suppress automatic summary model calls on the protected room text path."
        ),
    },
}
