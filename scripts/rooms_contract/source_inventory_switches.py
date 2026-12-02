"""R18 decisions at runtime boundaries that need no source literal on today's code.

Keys are production module paths, qualified functions and Python AST fragments. The
source inventory checks their continued presence alongside discovered comparisons.
Values specify the required behavior when a room assignment reaches the boundary.
"""

SWITCHES: dict[tuple[str, str], dict[str, str]] = {
    ("services/conversation_agent_context.py", "resolve_agent_context"): {
        "stream_attr('with_user_display_name_context')(chat_service.build_effective_prompt(agent), user)": (
            "Skip the private account display-name prompt on room starts and resumes."
        ),
        "archive_days=archive_days": (
            "Set the room's effective archive days to zero even when the organization retains history."
        ),
        "specs_for_agent(db, context, agent.id)": "Do not bind workflow chat tools for a room.",
        "live_tool_grants(db, conversation_id)": (
            "Never reload a hidden conversation's tool grants into a room assignment."
        ),
        "include_subagents and (not cfg.independent_job)": (
            "Require room parent and child authority, budget and protected tool support before delegation."
        ),
    },
    ("agent_runtime/runtime/memory_context.py", "_user_memory_context_in"): {
        "allowed_scopes_for(cfg.run_path, policy.allowed_scopes)": (
            "Give room starts and resumes no private read scopes before loading profiles or recall."
        ),
        "cfg.memory_search_scopes = scopes": "Keep search_memory unavailable in room runs.",
        "cfg.memory_recall_block = recall.block or None": (
            "Emit no private recall prompt or recalled-memory evidence for room runs."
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
        "cfg.user_id is not None and memory_write_policy != 'off'": (
            "Attach neither private memory writes nor shared memo proposal tools to room runs."
        ),
        "cfg.memory_search_scopes is not None": "Room model calls must have no private search_memory tool.",
        "MemoryRecallMiddleware(cfg.memory_recall_block)": (
            "Install no personal recall middleware on room model calls."
        ),
        "not governed and memory_access(cfg.run_path).memo_mount": (
            "Allow a configured owner memo read-only in legacy/shadow; governed rooms use opted-in reference text."
        ),
        "workflow_tools_for_run(cfg, run_id)": "The room tool list contains no workflow chat tool.",
    },
    ("agent_runtime/prepared_run_input_builder.py", "_freeze_agents_md"): {
        "not cfg.agent_id or memo_governed()": (
            "Freeze only the permitted read-only legacy memo; governed leases use the opted-in prompt."
        ),
    },
    ("agent_runtime/prepared_run_input_builder.py", "build_preparation_inputs"): {
        "interactive = not (trigger or cfg.independent_job)": (
            "Keep direct assignments interactive and withhold question tools until their room checks pass."
        ),
        "allow_children = not (cfg.goal_followup or cfg.independent_job)": (
            "A prepared room run needs checked parent, child, tool, output and budget before launching children."
        ),
        "MemoryRecallMiddleware(cfg.memory_recall_block)": (
            "A prepared room lease must carry no personal recall into the root model call."
        ),
    },
    ("services/prepared_run_adapter.py", "PreparedRunResolver.__call__"): {
        "self._memory.context(cfg, db)": (
            "Apply room private-memory exclusions during prepared resolution, including resumed leases."
        ),
    },
    ("agent_runtime/runtime_agent_preparation.py", "_prepare_agent"): {
        "include_ask_user=not is_trigger_mode": (
            "Use chat execution semantics; expose ask_user only after room question and response checks pass."
        ),
        "retention_days=cfg.archive_days if isinstance(cfg, OrganizationChatConfig) else None": (
            "Keep archive assembly enabled with zero retention to suppress unbounded fallback files."
        ),
    },
    ("agent_runtime/archive_summarization.py", "chat_archive_build"): {
        "backend.archive_days = retention_days if writes_enabled else 0": (
            "Keep zero effective days on the room backend even with organization archive writes enabled."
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
            "Every permitted room child uses the no-archive lease summarizer, including general-purpose."
        ),
    },
    ("approvals/tool_modes.py", "plan_for"): {
        "grants=frozenset(cfg.tool_grants)": (
            "Retain the chat approval plan with an empty room conversation-grant set."
        ),
    },
    ("models/approval_request.py", "<module>"): {
        "_in('source', APPROVAL_SOURCES)": (
            "Retain chat approval origin for bound room runs within the existing source vocabulary."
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
            "Never execute a room member's widget call with the original requester's MCP credentials."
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
