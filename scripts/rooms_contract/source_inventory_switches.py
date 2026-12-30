"""R18 decisions at runtime boundaries that need no source literal on today's code.

Keys are production module paths, qualified functions and Python AST fragments. The
source inventory checks their continued presence alongside discovered comparisons.
Values specify the required behavior when a room assignment reaches the boundary.
"""

SWITCHES: dict[tuple[str, str], dict[str, str]] = {
    ("authz/office_access.py", "office_writable"): {
        "rooms.reason == 'operator_stop' or decide(ROOM_OFFICE, stored).value is not True": (
            "Hide office reads and writes when Rooms is stopped or the office switch is off."
        ),
    },
    ("services/room_authors.py", "_roster_source"): {
        "authz.filter_visible(Principal.for_user(actor), 'can_run', candidates, "
        "legacy=[agent_object(row[0]) for row in agents if row[2] == actor.user_id], "
        "consistency='HIGHER_CONSISTENCY')": (
            "Resolve runnable agents for the current viewer before choosing roster details."
        ),
        "description if agent_object(agent_id) in runnable else None": (
            "Reveal the agent description only to its current authorized runner."
        ),
        "show_avatars = (await effective_setting(db, ROOM_PROFILE_PHOTOS, actor)).value is True": (
            "Honor the organization's room-photo switch before generating a protected image URL."
        ),
    },
    ("services/room_authors.py", "load_room_authors"): {
        "show_avatars = policy.mode == 'off'": (
            "Withhold photos under a text inspection policy that cannot inspect image contents."
        ),
        "_one_line(names.get(entry.description)) if entry.description else None": (
            "Use only the checked current description in its one-line roster projection."
        ),
        "(source, periods) != latest": "Discard a roster response whose source or periods changed.",
    },
    ("services/room_author_avatars.py", "read_room_avatar"): {
        "before != await current_ref()": (
            "Revalidate the same viewer and avatar version after reading the protected file."
        ),
    },
    ("agent_runtime/tool_factory.py", "create_tool_for_runtime"): {
        "is_room_clock_config(tool_config)": "Require the trusted room clock selection token.",
        "_build_current_datetime_tool(RoomClockTool)": "Build the selected native clock identity.",
    },
    ("agent_runtime/room_resource_connections.py", "recheck_resource_connections"): {
        "not is_clock_resource(tool, ctx) or not clock_approval_configured("
        "plan.agent.middleware_configs)": (
            "Recheck the clock registration and unconditional approval under the current actor."
        ),
        "not isinstance(ctx, RoomExecutionContext) or entry.credential_id is None": (
            "Recheck the news connection under the current room actor."
        ),
        "require_room_news_selection(db, ctx, RoomNewsSelection(entry.resource_id, "
        "entry.credential_id), plan=plan)": (
            "Authorize the previously selected news tool and personal credential together."
        ),
    },
    ("agent_runtime/room_clock_approval.py", "recheck_locked_clock"): {
        "room_policy_semantic_digest(policy) != connection.clock_policy_digest": (
            "Require the original clock disclosure policy under the execution lock."
        ),
    },
    ("agent_runtime/room_news_access.py", "_locked_resource"): {
        "room_policy_semantic_digest(current) != policy_digest": (
            "Require the original news disclosure policy under the execution lock."
        ),
    },
    ("agent_runtime/room_news_access.py", "_candidate"): {
        "statement.with_for_update(read=True, of=(Tool, Binding, Credential))": (
            "Keep the checked tool, binding and credential stable through opening."
        ),
        "not host_allowed(NEWS_HOST, hosts)": "Require registration for the actual destination.",
        "decision.kind != 'ask'": "Require unconditional approval under both runtime policies.",
    },
    ("agent_runtime/room_news_access.py", "room_news_headers"): {
        "resolved.credential_id != selection.credential_id": (
            "Open only the selected personal credential at the actual news request."
        ),
        "resolved.credential_subject_id != context.user_id": (
            "Keep the requester's credential subject through decryption."
        ),
    },
    ("services/platform/tenant_export_archive.py", "_write"): {
        "sources = safe_sources(sources, rooms, retain_room_records=True)": (
            "Exclude hidden conversations from export and apply redaction to room records."
        ),
    },
    ("services/room_timeline_audience.py", "RoomTimelineAudience.batch"): {
        "checks = {(p, permission, obj) for p in principals.values() for permission in "
        "('can_view', 'can_post')}": "Request separate read and post verdicts for each member.",
        "rights = await authz.permitted_checks(list(checks), consistency='HIGHER_CONSISTENCY') "
        "if multiplayer else checks": "Refresh all current recipient permissions in one batch.",
        "(p, 'can_view', obj) not in rights": "Deny a subscriber whose read grant is gone.",
        "scope.writable != (setting.value is True and room.archived_at is None and "
        "((p, 'can_post', obj) in rights))": (
            "A read-only member may stay connected while posting remains unavailable."
        ),
        "policy_identity = (policy.version, room_policy_semantic_digest(policy))": (
            "Recompute the current publication revision and its disclosure semantics."
        ),
        "viewer.policy_identity != policy_identity": (
            "Discard cached frames when the recipient's pinned disclosure policy changes."
        ),
        "scope.visibility_version != room.journal_visibility_version": (
            "Discard queued frames after edits, withdrawals or revocations invalidate history."
        ),
    },
    ("services/room_file_publications.py", "_store_publication"): {
        "stage_file_object(db, actor, room_id=room_id, checked=checked, before_put=validate)": (
            "Copy only the inspected bytes after rechecking their source and recipient."
        ),
        "target = await validate()": (
            "Recheck the requester, period, policy, candidate and version after staging the copy."
        ),
    },
    ("services/room_file_publications.py", "_public_views"): {
        "[view for view in views if view.id in remaining]": (
            "Release only files still visible after projecting the reader's attribution."
        ),
    },
    ("services/room_file_attribution.py", "published_file_views"): {
        "related_assignment_id=assignment_id if assignment_id in allowed else None": (
            "Include the related assignment only for a requester with current detail access."
        ),
        "directory.member_periods.get(receipt.actor_user_id) == receipt.member_period_id": (
            "Match the publishing actor's original and current memberships before showing a name."
        ),
    },
    ("services/room_file_names.py", "rename_file"): {
        "inspect_room_file(policy, scope=file_scope(actor, room_id, 'rename', command.id), "
        "filename=body.name, media_type=original.media_type, content=original.content, "
        "direction='ingress')": "Inspect the new name and original bytes under the rename command.",
    },
    ("services/room_file_publications.py", "publish_candidate"): {
        "candidate_content(db, actor, room_id=room_id, version_id=candidate_id, publishing=True, "
        "authz=authz)": "Reopen the requester's selected immutable version for publication.",
    },
    ("routers/room_timeline.py", "_opening"): {
        "get_org_context(request, user, db)": (
            "Resolve the room reader from the authenticated user."
        ),
        "access_expires_at(request, user.id)": (
            "Carry the authenticated session expiry into observation."
        ),
    },
    ("routers/room_timeline.py", "room_snapshot"): {
        "opened.reader.snapshot(opened.actor, opened.expires, room_id, None, limit=limit)": (
            "Open the authenticated reader's public room snapshot."
        ),
    },
    ("routers/room_timeline.py", "assignment_snapshot"): {
        "opened.reader.snapshot(opened.actor, opened.expires, room_id, "
        "assignment_id, limit=limit)": (
            "Request the named assignment under the reader's own current authority."
        ),
    },
    ("routers/room_timeline.py", "agent_work_history"): {
        "opened.reader.agent_history(opened.actor, opened.expires, room_id, agent_id, "
        "current, offset, limit)": (
            "Read only the selected assignee's permitted attempts in the authenticated room."
        ),
    },
    ("routers/room_timeline.py", "room_work_items"): {
        "opened.reader.work_items(opened.actor, opened.expires, room_id, group, offset, "
        "limit, proposal, kind=kind)": (
            "Count and page the viewer's authorized work using the requested proposal "
            "or approval filter."
        ),
    },
    ("routers/room_timeline.py", "room_history"): {
        "opened.reader.snapshot(opened.actor, opened.expires, room_id, None, before=before, "
        "thread_id=thread, first_unread=first_unread, read_evidence=read_evidence, "
        "viewer_cursor=viewer_cursor, bidirectional=bidirectional or "
        "thread is not None or after is not None, "
        "around=around, after=after, limit=limit)": (
            "Read bounded Room or thread history with its authenticated viewer and fixed horizon."
        ),
    },
    ("routers/room_timeline.py", "report_room_read"): {
        "record_room_read(db, actor, room_id, report)": (
            "Check current recipient authority and page evidence before changing read state."
        ),
    },
    ("routers/room_timeline.py", "room_observation"): {
        "opened.reader.observe(opened.actor, opened.expires, room_id, None, after=after, "
        "live_provenance=live_provenance)": (
            "Scope room observation to the current viewer and session. Only subscribers that "
            "opt in receive the distinction between live activity and replay."
        ),
    },
    ("routers/room_timeline.py", "assignment_observation"): {
        "opened.reader.observe(opened.actor, opened.expires, room_id, "
        "assignment_id, after=after)": (
            "Require the specified assignment and current user for its private observation."
        ),
    },
    ("services/room_timeline_stream_db.py", "journal_keys"): {
        "select(RoomEvent.seq, RoomEvent.id)": (
            "The shared per-room reader distributes only positions and event references."
        ),
        "RoomEventRef(seq, ident)": (
            "Keep raw content and recipient metadata out of the shared cache."
        ),
    },
    ("security/room_timeline_cursor.py", "_scope"): {
        "fields = ['moldy.room.timeline.v1', str(actor.tenant_id), str(actor.org_id), "
        "str(room_id), str(actor.user_id), str(assignment_id) if assignment_id else 'summary', "
        "visibility, purpose]": (
            "Bind a cursor to its audience, authority revision and read purpose."
        ),
    },
    ("security/room_timeline_cursor.py", "open_position"): {
        "tag != 'room-timeline-v1' or expires <= int(time.time()) or position > through or "
        "(not hmac.compare_digest(scope, expected))": (
            "Reject a stale or differently scoped cursor before resuming a journal read."
        ),
    },
    ("services/room_timeline_transport.py", "RoomTimelineTransport.snapshot"): {
        "_check_scope(scope, fresh)": "Recheck the recipient's scope at snapshot delivery.",
        "_live_session(expires)": "Apply session expiry to both snapshot admission and delivery.",
    },
    ("services/room_timeline_transport.py", "RoomTimelineTransport.observe"): {
        "RoomStreamKey(actor.tenant_id, actor.org_id, room_id)": (
            "Share journal references only within this tenant, organization and room."
        ),
        "open_position(after, actor, room_id, assignment_id, scope.visibility_digest, 'stream')": (
            "Authenticate the cursor's stream purpose and scope before registering the reader."
        ),
        "self.audience.register(sub.member, TimelineViewer(actor, scope, expires, roster_hint, "
        "detail_hint))": (
            "Register the authenticated session, recipient and assignment for the live connection."
        ),
    },
    ("services/room_timeline_transport.py", "RoomTimelineTransport._project_batch"): {
        "self.audience.for_frame(key, sub.member)": (
            "Revalidate the audience before opening the recipient's projection transaction."
        ),
        "project_room_event(db, actor, scope, event)": (
            "Project each candidate using the recipient scope that passed the current check."
        ),
    },
    ("services/room_timeline_transport.py", "RoomTimelineTransport._guard_private"): {
        "tuple(map(encode_frame, frames)) != group.frames[:-1]": (
            "Discard a queued private bundle if current recipient projection differs."
        ),
    },
    ("services/room_timeline_transport.py", "RoomTimelineTransport._stream"): {
        "live_provenance and group.seq > opened_through": (
            "Mark a visible room event as live only after the subscriber's opening watermark."
        ),
        "self.audience.for_frame(key, sub.member)": (
            "Reauthorize the subscriber immediately before each content frame."
        ),
        "self._guard_private(actor, scope, group)": (
            "Revalidate private content already waiting in this recipient's queue."
        ),
    },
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
        "run.metadata_json = {**metadata, ROOM_CONTROL_METADATA_KEY: ROOM_CONTROL_VERSION}": (
            "Stamp the control protocol when a newly bound Room text run reserves its turn."
        ),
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
        "return room_job_type(row.admission_detector_version, "
        "room_text=policy.surface == 'room_text', control_version=version)": (
            "Route pinned control-enabled Room runs to v5. Keep unmarked Room text on v4 and "
            "preserve detector-specific routing for earlier hidden Room conversations."
        ),
        "policy is None or policy != run_policy": (
            "Require the saved Room input and run to agree even when inspection was off."
        ),
    },
    ("conversation_runs/jobs.py", "_run_binding"): {
        "run.metadata_json[ROOM_CONTROL_METADATA_KEY].label('control_pin')": (
            "Select the control version from the persisted physical run."
        ),
        "run.metadata_json.op('->')(ROOM_CONTROL_METADATA_KEY)"
        ".is_not(None).label('has_control_pin')": (
            "Distinguish an absent historical marker from an invalid explicit JSON null."
        ),
    },
    ("authz/room_execution_provenance.py", "load_run_control_version"): {
        "metadata[ROOM_CONTROL_METADATA_KEY]": "Restore the control marker for the bound run.",
        "metadata.op('->')(ROOM_CONTROL_METADATA_KEY).is_not(None)": (
            "Retain key presence when restoring execution authority."
        ),
        "versions.keys() != run_ids": "Require the physical run and any parent under its scope.",
    },
    ("authz/room_execution_scope.py", "_resolve"): {
        "control_version=await load_run_control_version(db, run) if run is not None else None": (
            "Read the scoped physical protocol pin when issuing the verified actor context."
        ),
    },
    ("conversation_runs/room_controls.py", "<module>"): {
        "ROOM_CONTROL_METADATA_KEY: Final = 'room_control_version'": (
            "Preserve the persisted physical control marker across worker upgrades."
        ),
        "ROOM_CONTROL_VERSION: Final = 6": "Stamp the verified v6 protocol on new Room runs.",
    },
    ("services/conversation_agent_context.py", "resolve_agent_context"): {
        "stream_attr('with_user_display_name_context')('', user)": (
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
        "include_subagents and (not cfg.independent_job) and (not cfg.room_text_only)": (
            "Withhold subagent configuration on the protected room text surface. "
            "Other eligible room runs require a verified parent, child, budget and tool surface."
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
        "MemoryRecallMiddleware(cfg.memory_recalls_placed)": (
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
        "interactive = not (trigger or cfg.independent_job or cfg.room_text_only)": (
            "Withhold interactive-tool instructions when a protected room assignment uses "
            "the text-only runtime. Direct interactive rooms still require their own tool checks."
        ),
        "allow_children = not (cfg.goal_followup or cfg.independent_job)": (
            "A prepared room run needs checked parent, child, tool, output and budget "
            "before launching children."
        ),
        "MemoryRecallMiddleware(cfg.memory_recalls_placed)": (
            "A prepared room lease must carry no personal recall into the root model call."
        ),
    },
    ("agent_runtime/deep_agent_factory.py", "build_agent_impl"): {
        "graph._moldy_room_news_approval = True": (
            "Mark the compiled graph only when its registered native news approval is present."
        ),
        "graph._moldy_room_datetime_approval = True": (
            "Mark the final graph only after settling the actual clock and its approval policy."
        ),
        "compatible_subagents = guard_room_children(compatible_middleware, compatible_subagents)": (
            "Attach the current room authority to every delegated child in the direct compiler."
        ),
        "compatible_middleware = text_model_stack(compatible_middleware, "
        "conversation_gate, guard)": (
            "Protected text runs install the model stack that removes tools and "
            "automatic summarization."
        ),
    },
    ("agent_runtime/runtime/gateway_chat.py", "build_candidate"): {
        "options.pop('allow_env_fallback', None)": (
            "Use the verified room model credential even when a vendor SDK has a host API key."
        ),
    },
    ("agent_runtime/lease_dispatch_permit.py", "open_dispatch_permit"): {
        "(room.run_id, room.conversation_id) != (binding.run_id, binding.conversation_id)": (
            "Require the prepared binding and the verified room to name the same run and thread."
        ),
        "lock_room_dispatch_owner(db, room, current_run_fence())": (
            "Require the current room owner's fence before opening a prepared dispatch permit."
        ),
        "prepared_room_actor_policy(lease, kind=kind, descriptor_id=descriptor_id)": (
            "Reauthorize the captured actor for the actual prepared dispatch descriptor "
            "before dispatch."
        ),
    },
    ("conversation_gate/room_model_supplements.py", "lock_room_dispatch_owner"): {
        "proof.require_scope(execution_scope(room))": "Require the same room execution scope.",
        "lock_row(db, proof.cursor, LockClass.RUN, fence.run_id, run_fence_statement(fence))": (
            "Lock the exact run generation before permitting any external dispatch."
        ),
    },
    ("agent_runtime/lease_bound_tool.py", "LeaseBoundToolMiddleware.awrap_tool_call"): {
        "await self._room_receipts.awrap_tool_call(request, handler)": (
            "Record and replay prepared Room tool effects through the physical worker receipt."
        ),
    },
    (
        "agent_runtime/recovery_tool_middleware.py",
        "RecoveryToolMiddleware.awrap_tool_call",
    ): {
        "(request.tool is ask_user or native_question) and "
        "request.tool_call.get('name') == ask_user.name": (
            "Only the built-in question or its pinned Room variant can use the requester's "
            "durable wait."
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
    ("agent_runtime/skill_executor.py", "_create_skill_execute_tool"): {
        "output_dir = None if ctx.requires_sandbox else ctx.output_dir": (
            "Room skills cannot copy sandbox output into a personal chat directory or return "
            "its private download URL."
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
        "include_ask_user=not unwatched": (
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
        "execute_app_tool({'name': tool.name, 'mcp_tool_name': tool.name, 'mcp_tool_id': "
        "str(tool.id), 'mcp_server_id': str(context.server.id), 'mcp_server_name': "
        "context.server.name, 'mcp_server_url': context.server.url, 'mcp_server_transport': "
        "context.server.transport, 'mcp_transport_headers': auth.headers, 'credential_id': "
        "str(auth.credential_id) if auth.credential_id else None, 'credential_mode': "
        "context.server.credential_mode, 'profile_id': str(auth.profile_id) if auth.profile_id "
        "else None, CONNECTION_REVISION: auth.connection_revision, "
        "'mcp_call_timeout_seconds': context.server.call_timeout_seconds, "
        "'mcp_approved_definition': review.runtime_definition(tool), "
        "'mcp_reviewed_fingerprint': tool.approved_fingerprint, 'agent_id': str(agent_id), "
        "'run_id': str(context.run.id), 'conversation_id': "
        "str(context.binding.conversation_id), 'tenant_id': "
        "str(context.org_context.tenant_id), 'org_id': str(context.org_context.org_id), "
        "'user_id': str(context.org_context.user_id)}, arguments, call_mcp_tool_once)": (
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
        "tools = allowed_room_tools(policy, room, request.tools)": (
            "Derive the offered tools from the bound room execution and its pinned policy."
        ),
        "request.override(messages=messages, system_message=system, tools=list(tools), "
        "tool_choice=None)": (
            "Send checked messages with only the authorized tools. Earlier room text has none."
        ),
    },
    ("conversation_gate/model_middleware.py", "_TextProvider._send"): {
        "checked.tools": (
            "Buffer provider output only for an offered tool that passed the room request check."
        ),
        "options: dict[str, Any] = {'disable_streaming': True}": (
            "Prevent partial tool argument JSON from reaching native callbacks."
        ),
        "options['streaming'] = False": (
            "Disable provider-specific streaming before invoking the copied tool model."
        ),
    },
    ("conversation_gate/model_middleware.py", "text_model_stack"): {
        "middleware_name(item) not in (SUMMARIZATION_MIDDLEWARE_NAME, CACHING_MIDDLEWARE_NAME)": (
            "Suppress automatic summary model calls on the protected room text path, and mark "
            "prompt caching only after the request checks."
        ),
    },
}
