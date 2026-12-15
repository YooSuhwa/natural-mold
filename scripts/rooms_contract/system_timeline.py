"""Room timeline reads cross from shared journal references into a live recipient's projection."""

HANDOFFS = frozenset(
    {
        "timeline_scope",
        "timeline_work_source",
        "assignment_detail_authority",
        "authorize_assignment_detail",
        "project_room_event",
        "project_timeline_page",
        "project_around",
        "journal_keys",
        "for_frame",
        "room_roster_hint",
        "read_room_roster_guard",
        "answer_target",
        "answer_source",
        "read_room_answer_slot",
        "pending_wait_controls",
        "current_wait_candidates",
        "current_approval_for_work",
        "read_office_collaboration",
        "project_current_wait",
        "project_supplement_review",
        "room_detail_hints",
        "project_common_public_posts",
        "prepare_group_public_posts",
        "render_group_public_post",
    }
)

ENTRIES = {
    "services.room_activity._activity": ("journal", "timeline_scope timeline_work_source"),
    "services.room_notifications.notice_links": ("journal", "timeline_scope"),
    "services.room_notifications._work_link": (
        "journal",
        "assignment_detail_authority project_current_wait timeline_scope timeline_work_source",
    ),
    "services.room_builder_return.builder_target": (
        "assignment",
        "authorize_room require_room_work_audience timeline_scope routing_request_text",
    ),
    "services.room_read_positions.record_room_read": ("journal", "timeline_scope"),
    "services.room_request_routing.route_request": (
        "assignment",
        "pending_request timeline_scope reserve_room_router_call settle_room_router_call",
    ),
    "services.room_request_routing._assign_selected": (
        "assignment",
        "require_room_control_workers timeline_scope pending_request execute_task_control",
    ),
    "services.room_timeline_transport.RoomTimelineTransport._work_reader": (
        "journal",
        "timeline_scope",
    ),
    "services.room_timeline_transport.RoomTimelineTransport.office_collaboration": (
        "journal",
        "_work_reader office_writable read_office_collaboration _section authorize_room _live_session",
    ),
    "services.room_timeline_transport.RoomTimelineTransport.office_record": (
        "journal",
        "_work_reader office_writable read_office_work_record _section verify_office_record_audience _live_session",
        "Verify the office feature, session and assignment audience again after reading the exact run.",
    ),
    "services.office_work_record.read_office_work_record": (
        "journal",
        "timeline_work_source assignment_detail_authority RoomRunDetailAudience require_room_work_audience",
        "A room viewer may read public state changes. Every private trace requires authority over its exact physical run.",
    ),
    "services.office_work_record.verify_office_record_audience": (
        "journal",
        "timeline_work_source assignment_detail_authority",
        "Recheck the matching attempt and audience in a fresh transaction before delivery.",
    ),
    "services.room_active_assignments.read_office_collaboration": (
        "journal",
        "require_actor _latest_assignment_events project_assignment from_assignment",
    ),
    "services.room_work_items.work_items": (
        "approval",
        "require_actor current_wait_candidates _task_items",
    ),
    "services.room_work_items._task_items": (
        "journal",
        "assignment_detail_authority current_approval_for_work project_current_wait "
        "timeline_scope timeline_work_source",
    ),
    "services.room_timeline_stream_db.create_room_timeline_hub": (
        "journal",
        "journal_keys journal_watermarks RoomTimelineHub",
    ),
    "services.room_timeline_stream_db.journal_keys": (
        "journal",
        "tenant_session SessionTenant RoomEvent RoomEventRef",
        "The replica may share only the ordered journal position and opaque row ID.",
    ),
    "services.room_timeline_stream._RoomReader._check": (
        "journal",
        "_check subscription_id close",
    ),
    "services.room_timeline_audience._live_roles": (
        "journal",
        "room_member_paths RoomMemberPeriod source_confirmed",
    ),
    "services.room_timeline_audience.RoomTimelineAudience.register": (
        "journal",
        "user_id assignment_id subscription_id",
    ),
    "services.room_timeline_audience.RoomTimelineAudience.batch": (
        "journal",
        "permitted_checks roster_guard_snapshot read_room_roster_guard room_roster_hint room_detail_hints _live_roles "
        "AuthzRevocation blocked_objects effective_setting read_room_publication_policy "
        "timeline_scope",
    ),
    "services.room_timeline_audience.RoomTimelineAudience._flush": (
        "journal",
        "database batch _resolve",
    ),
    "services.room_timeline_audience.RoomTimelineAudience.for_frame": (
        "journal",
        "_flush add_done_callback Context",
    ),
    "services.room_timeline_audience.RoomTimelineAudience.for_frame.finished": (
        "journal",
        "_resolve",
    ),
    "services.room_timeline_audience.RoomTimelineAudience._resolve": (
        "journal",
        "subscription_id UNAVAILABLE set_result",
    ),
    "services.room_timeline_roster_guard.room_roster_hint": ("journal", "read_room_roster_guard"),
    "services.room_timeline_progress.project_room_progress": (
        "assignment",
        "assignment_detail_authority timeline_work_source read_approved_room_progress allows_progressive_text",
    ),
    "services.room_timeline_roster_guard.read_room_roster_guard": (
        "journal",
        "_roster_query source_confirmed",
    ),
    "services.room_timeline_roster_guard._roster_query": (
        "journal",
        "room_member_paths active_room_periods live_room_agent_predicate ResourceGrant "
        "GroupMember AuthzRevocation AuthzOutbox",
    ),
    "services.room_timeline_detail_guard.room_detail_hints": (
        "assignment",
        "RoomRequest RoomMemberPeriod RoomMessageVersion RoomCommandReceipt RoomEvent "
        "RoomAssignmentRun RoomExecutionBinding ConversationRunInput RoomDelivery EmergencyStop "
        "RoomDetailHint get_keys",
    ),
    "services.room_timeline_scope.timeline_scope": (
        "journal",
        "authorize_room require_room_revocations_clear room_execution_period effective_room_role "
        "room_permissions read_room_publication_policy authorize_assignment_detail "
        "load_room_authors",
    ),
    "services.room_authors.load_room_authors": (
        "journal",
        "room_execution_period _roster_source authorize_room inspect_display_names "
        "recheck_display_policy",
    ),
    "services.office_appearance._target": (
        "journal",
        "office_writable authorize_room load_room_authors lock_execution_prefix "
        "room_execution_period live_room_agent_predicate read_room_publication_policy editable_agents",
    ),
    "services.office_appearance.editable_agents": (
        "journal",
        "require_room_revocations_clear filter_visible",
    ),
    "services.office_roster.read": (
        "journal",
        "office_writable authorize_room load_room_authors live_room_agent_predicate "
        "owned_room_agent_predicate editable_agents room_permissions",
    ),
    "services.rooms_participants._period": (
        "journal",
        "room_execution_period rooms_multiplayer",
    ),
    "services.rooms_participants._current_access": (
        "journal",
        "authorize_room require_room_revocations_clear _period",
    ),
    "services.room_timeline_snapshot.snapshot_page": (
        "journal",
        "open_position project_around project_timeline_page",
    ),
    "services.room_timeline_transport.RoomTimelineTransport.snapshot": (
        "journal",
        "_live_session snapshot_journal timeline_scope snapshot_page _check_scope "
        "snapshot_response",
    ),
    "services.room_timeline_transport.RoomTimelineTransport.observe": (
        "journal",
        "_live_session roster_guard_snapshot room_roster_hint room_detail_hints timeline_scope "
        "open_position journal_watermark subscribe register start_after",
    ),
    "services.room_timeline_transport.RoomTimelineTransport._project_batch": (
        "journal",
        "for_frame try_project _candidates project_room_event encode_group",
    ),
    "services.room_timeline_fanout.RoomPublicPostFanout.try_project": (
        "journal",
        "get_run_secrets _Reader _flush Context",
    ),
    "services.room_timeline_fanout.RoomPublicPostFanout._project": (
        "journal",
        "for_frame RoomEvent SessionTenant project_common_public_posts encode_group ensure_open",
    ),
    "services.room_timeline_projection._take": (
        "journal",
        "prepare_group_public_posts render_group_public_post _page_bundle",
    ),
    "services.room_timeline_projection.project_common_public_posts": (
        "journal",
        "get_run_secrets require_actor prepare_group_public_posts render_group_public_post "
        "_domain_frames",
    ),
    "services.room_timeline_messages.prepare_group_public_posts": (
        "journal",
        "require_actor _published_versions _matching_receipt _admitted_text "
        "RoomMessageFile RoomMessageFileOutput",
    ),
    "services.room_timeline_messages.render_group_public_post": (
        "journal",
        "require_actor matches_ingress_read _display_text message_author message_capabilities",
    ),
    "services.room_timeline_transport._candidates": (
        "journal",
        "RoomEvent recipient_user_id room_id tenant_id org_id",
    ),
    "services.room_timeline_transport.RoomTimelineTransport._guard_private": (
        "journal",
        "roster_guard_snapshot timeline_scope _check_scope _candidates project_room_event "
        "encode_frame snapshot_required",
    ),
    "services.room_timeline_transport.RoomTimelineTransport._stream": (
        "journal",
        "for_frame _guard_private ensure_open",
    ),
    "services.room_timeline_projection._scope_events": (
        "journal",
        "RoomEvent RoomAssignment RoomRequest audience recipient_user_id member_period_id",
    ),
    "services.room_timeline_projection._bundle": (
        "journal",
        "require_actor project_message project_assignment project_result project_item",
    ),
    "services.room_timeline_messages.project_message": (
        "journal",
        "require_actor _current _anchors message_author message_capabilities",
    ),
    "services.room_timeline_messages._current": (
        "journal",
        "load_current_room_message_source _display_text",
    ),
    "services.room_timeline_messages.load_current_room_message_source": (
        "journal",
        "_published_versions _matching_receipt _admitted_text _verified_tombstone",
    ),
    "services.room_timeline_messages._admitted_text": ("journal", "verify_room_message_version"),
    "services.room_timeline_messages._display_text": ("journal", "checked_message_text"),
    "services.room_timeline_messages.message_author": (
        "journal",
        "member_periods with_posted_names RoomTimelineAuthor",
    ),
    "services.room_timeline_messages.public_room_message_slot": (
        "journal",
        "_current _MessageReadScope matches_ingress_read",
    ),
    "services.room_timeline_work_scope.timeline_work_source": (
        "assignment",
        "require_room_work_audience RoomAssignmentSummaryAudience public_room_message_slot "
        "read_room_publication_policy",
    ),
    "services.room_timeline_work_scope.assignment_detail_authority": (
        "assignment",
        "load_room_work_actor resolve_agent_run_identity require_room_work_audience "
        "RoomRunDetailAudience",
    ),
    "services.room_timeline_work_scope.authorize_assignment_detail": (
        "assignment",
        "timeline_work_source assignment_detail_authority",
    ),
    "services.room_timeline_assignments.project_assignment": (
        "assignment",
        "_recipient timeline_work_source assignment_detail_authority followup_placement",
    ),
    "services.room_timeline_assignments.project_result": (
        "assignment",
        "_recipient timeline_work_source public_room_message_slot read_room_result_event",
    ),
    "services.room_timeline_assignments.project_item": (
        "journal",
        "_recipient _wait_item project_supplement_review visible_file_metadata",
    ),
    "services.room_timeline_supplements.project_supplement_review": (
        "assignment",
        "RoomSupplement RoomCommandReceipt timeline_work_source assignment_detail_authority",
    ),
    "services.room_timeline_assignments._wait_item": (
        "approval",
        "require_room_work_audience RoomWaitAudience room_context_for_approval "
        "room_context_for_question timeline_work_source pending_wait_controls",
    ),
    "services.room_timeline_assignments.current_wait_candidates": (
        "approval",
        "ApprovalRequest RoomQuestionWait RoomEvent",
    ),
    "services.room_timeline_assignments.current_approval_for_work": (
        "approval",
        "require_actor current_wait_candidates RoomWaitAudience pending_wait_controls",
    ),
    "services.room_timeline_assignments.project_current_wait": (
        "approval",
        "require_actor current_wait_candidates _wait_item",
    ),
    "services.room_active_assignments.active_assignments": (
        "approval",
        "require_actor project_assignment current_wait_candidates project_item",
    ),
    "services.room_timeline_projection.project_timeline_page": (
        "journal",
        "require_actor _take _latest _page project_current_wait",
    ),
    "services.room_answer_source.answer_target": (
        "approval",
        "RoomQuestionWait RoomAssignment RoomRequest require_room_work_actor member_period_id",
    ),
    "services.room_answer_source.answer_source": (
        "approval",
        "answer_target room_context_for_question RoomAssignmentRun admission_policy_for_input "
        "admission_policy_for_run ROOM_CONTROL_VERSION room_question_runtime_enabled "
        "room_policy_semantic_digest room_text_commands_available "
        "room_checkpoint_interrupts room_wait_kind require_product_connection ag_ui_request_digest "
        "receipt_digests _field_shape",
    ),
    "services.room_answer_source._field_shape": (
        "approval",
        "product_question_value product_connection RoomAnswerSlot",
    ),
    "services.room_answer_source.read_room_answer_slot": (
        "approval",
        "answer_source answer_secrets check_option_display checked_message_text "
        "is_private_egress_identifier stale_answer RoomAnswerSlot",
    ),
    "services.room_answer_source.answer_secrets": (
        "approval",
        "collect_strict_history_secrets HistorySecretSourceError prepare_secret_values",
    ),
    "services.room_answer_options.check_option_display": (
        "approval",
        "require_visible_options checked_message_text",
    ),
    "services.room_timeline_answers.pending_wait_controls": (
        "approval",
        "require_actor room_text_commands_available pending_room_approval_tool "
        "read_room_answer_slot _display",
    ),
}

FORWARDED = {
    "services.room_authors.load_room_authors": (
        "room_execution_period(actor, room_id, multiplayer=rooms_multiplayer(authz))",
        "_roster_source(db, actor, current, authz, None, show_avatars=show_avatars)",
        "period != await db.scalar(room_execution_period(actor, room_id, "
        "multiplayer=rooms_multiplayer(authz)))",
    ),
    "services.rooms_participants._current_access": (
        "await _period(db, actor, room_id, authz) != period",
    ),
    "services.room_timeline_scope.timeline_scope": (
        "room_execution_period(actor, room_id, multiplayer=shared)",
        "authorize_assignment_detail(db, actor, room_id, assignment_id, service)",
        "[[str(user_id), str(period_id)] for user_id, period_id in "
        "sorted(directory.member_periods.items()) if directory.get('user', user_id) is not None]",
    ),
    "services.room_timeline_roster_guard._roster_query": (
        "active_room_periods(tenant_id, org_id, room_id, stamp)",
    ),
    "services.room_timeline_messages.message_author": (
        "directory.member_periods.get(author_user_id) != member_period_id",
    ),
    "services.room_timeline_messages._current": ("_display_text(scope.policy, stored.body)",),
    "services.room_timeline_messages._admitted_text": (
        "verify_room_message_version(source, current, command)",
    ),
    "services.room_timeline_projection._scope_events": (
        "q.requester_user_id == scope.user_id",
        "q.member_period_id == scope.period_id",
        "a.id == scope.assignment_id",
    ),
    "services.room_timeline_projection.project_room_event": (
        "await _bundle(db, actor, scope, event, surface='stream')",
    ),
    "services.room_timeline_projection._bundle": (
        "scope.require_actor(actor)",
        "await project_assignment(db, actor, scope, event, surface=surface)",
        "event.recipient_user_id == scope.user_id",
        "event.assignment_id != scope.assignment_id",
    ),
    "services.room_timeline_transport.RoomTimelineTransport.snapshot": (
        "_check_scope(scope, fresh)",
        "snapshot_response(actor, fresh, page, through)",
    ),
    "services.room_timeline_transport.RoomTimelineTransport.observe": (
        "open_position(after, actor, room_id, assignment_id, scope.visibility_digest, 'stream')",
        "TimelineViewer(actor, scope, expires, roster_hint, detail_hint)",
    ),
    "services.room_timeline_audience.RoomTimelineAudience._flush": (
        "self.batch(key, members, transmitting=True)",
        "tuple(m for m, fs in waiting.items() if any(not f.done() for f in fs))",
    ),
    "services.room_timeline_audience.RoomTimelineAudience.batch": (
        "(detail.requester, detail.period) != (who.user_id, current[0])",
        "(p, 'can_request', obj) not in rights",
        "(p, 'can_run', f'agent:{detail.agent}') not in rights",
    ),
    "services.room_timeline_transport.RoomTimelineTransport._project_batch": (
        "self.public_posts.try_project(key, refs, sub, actor, scope)",
        "project_room_event(db, actor, scope, event)",
        "encode_group(actor, scope, event, projected)",
    ),
    "services.room_timeline_fanout.RoomPublicPostFanout.try_project": (
        "scope.assignment_id is not None or get_run_secrets()",
    ),
    "services.room_timeline_fanout.RoomPublicPostFanout._project": (
        "self._audience.for_frame(key, reader.sub.member)",
        "zip(readers, decisions, strict=True)",
        "e.audience == 'room'",
        "project_common_public_posts(db, events, "
        "[(reader.actor, reader.scope) for reader in readers])",
        "encode_group(reader.actor, reader.scope, event, projections[event.id][i])",
    ),
    "services.room_timeline_projection._take": (
        "prepare_group_public_posts(db, actor, scope, candidates)",
        "render_group_public_post(actor, scope, post)",
        "_page_bundle(db, actor, scope, event)",
    ),
    "services.room_timeline_projection.project_common_public_posts": (
        "access.require_actor(recipient)",
        "render_group_public_post(recipient, access, post)",
    ),
    "services.room_timeline_messages.prepare_group_public_posts": (
        "_matching_receipt(source, current, command, publication)",
        "_admitted_text(source, current, command, publication)",
    ),
    "services.room_timeline_messages.render_group_public_post": (
        "_display_text(scope.policy, post.body)",
        "message_author(scope, post.author_user_id, post.member_period_id, post.posted_name)",
    ),
    "services.room_timeline_transport.RoomTimelineTransport._guard_private": (
        "_check_scope(scope, fresh)",
        "_candidates(fresh, [group.event_id])",
        "project_room_event(db, actor, fresh, event)",
    ),
    "services.room_timeline_transport._candidates": (
        "e.recipient_user_id == scope.user_id",
        "e.room_id == scope.room_id",
    ),
    "services.room_timeline_work_scope.timeline_work_source": (
        "RoomAssignmentSummaryAudience(request.id, attempt.id)",
        "current[0] != message.current_version",
    ),
    "services.room_timeline_work_scope.assignment_detail_authority": (
        "(request.requester_user_id, request.member_period_id) != (actor.user_id, period_id)",
        "RoomRunDetailAudience(request.id, attempt.id, run_id)",
    ),
    "services.room_timeline_assignments.project_assignment": (
        "(event.request_id, event.attempt_no, scope.period_id) != "
        "(request.id, attempt.attempt_no, work.period_id)",
        "event.audience == 'requester' and (not detail)",
        "surface in ('timeline', 'stream')",
        "event.seq if surface == 'stream' else None",
        (
            "await can_publish_assignment_result(db, actor, room_id=scope.room_id, "
            "assignment_id=attempt.id, authz=scope.authz, through_seq=through_seq)"
        ),
        "bool(controls and live and detail and message.author_user_id == actor.user_id "
        "and 'can_request' in scope.permissions "
        "and room_text_commands_available() "
        "and await followup_placement(db, actor, attempt, authz=scope.authz) is not None)",
        "await peer_exchanges(db, actor, scope, attempt, request) "
        "if work.has_text and (collaboration or peer_wait) else []",
        (
            "await plan_progress(db, request, attempt.id, through_seq=through_seq, "
            "can_publish=can_publish) if collaboration and detail else None"
        ),
        "await visible_handoff(db, actor, attempt, scope.authz) if collaboration and detail else None",
    ),
    "services.room_timeline_supplements.project_supplement_review": (
        "source.member_period_id == scope.period_id",
        "source.requester_user_id == actor.user_id",
        "receipt.actor_user_id == source.requester_user_id",
        "receipt.member_period_id == source.member_period_id",
        "assignment_detail_authority(db, actor, work.attempt, work.request, "
        "work.period_id, scope.authz)",
    ),
    "services.room_timeline_assignments._wait_item": (
        "grant.member_period_id != scope.period_id",
        "(proof.room_id, proof.request_id, proof.assignment_id, proof.member_period_id) != "
        "(scope.room_id, event.request_id, event.assignment_id, scope.period_id)",
        "pending_wait_controls(db, actor, scope, target)",
    ),
    "services.room_timeline_assignments.current_wait_candidates": (
        "event.recipient_user_id == actor.user_id",
    ),
    "services.room_timeline_assignments.current_approval_for_work": (
        "scope.archived or scope.assignment_id not in (None, assignment_id)",
        "RoomEvent.assignment_id == assignment_id",
        "RoomEvent.seq <= through",
        "len(candidates) != 1",
        "event.kind != 'approval.status' or event.request_id != request_id",
        "RoomWaitAudience(request_id, assignment_id, event.origin_id, 'approval')",
        "pending_wait_controls(db, actor, scope, target)",
        "event.origin_id if controls.can_decide else None",
    ),
    "services.room_work_items._task_items": (
        "not detail or attempt is None or attempt.request_id != request.id",
        "current_approval_for_work(db, actor, scope, assignment_id=attempt.id, "
        "request_id=request.id, through=through)",
    ),
    "services.room_timeline_assignments.project_current_wait": (
        "RoomEvent.seq <= through",
        "RoomEvent.assignment_id == scope.assignment_id",
        "_wait_item(db, actor, scope, candidates[0])",
    ),
    "services.room_active_assignments.active_assignments": (
        "project_assignment(db, actor, scope, event, "
        "surface='active_collaboration' if include_collaboration else 'active')",
        "include_decisions and scope.writable",
        "rows[assignment_id].attempt_no != event.attempt_no",
        "project_item(db, actor, scope, event)",
        "item is not None and item.can_decide",
    ),
    "services.room_active_assignments.read_office_collaboration": (
        "_latest_assignment_events(actor, scope).where(RoomAssignment.id.in_(assignment_ids))",
        "project_assignment(db, actor, scope, event)",
        "RoomActiveCollaboration.from_assignment(entry)",
    ),
    "services.room_timeline_projection.project_timeline_page": (
        "project_current_wait(db, actor, scope, through=through)",
    ),
    "services.room_answer_source.answer_target": (
        "w.target_user_id == actor.user_id",
        "r.requester_user_id == actor.user_id",
        "a.request_id == r.id",
        "period.id != request.member_period_id",
    ),
    "services.room_answer_source._field_shape": (
        "room_recording.product_question_value(item)",
        "product_connection(item)",
        "RoomAnswerSlot(token, 'connection', attempt=native.attempt, "
        "connection=None if requester is None else _connection_of(native.payload, requester))",
        "RoomAnswerSlot(token, 'option', value['question'], tuple(enumerate(choices)))",
    ),
    "services.room_answer_source.answer_source": (
        "answer_target(db, actor, authz, room_id, assignment_id, wait_id)",
        "context.control_version != ROOM_CONTROL_VERSION",
        "room_question_runtime_enabled(stamped)",
        "room_recording.room_checkpoint_interrupts(db, run, context)",
        "interrupts[0].interrupt_id != wait.interrupt_id",
        "room_recording.room_wait_kind(interrupts[0]) != wait.kind",
        "require_product_connection(db, context, run, interrupt, policy)",
        "_field_shape(wait.kind, interrupt, token, actor.user_id)",
        "ag_ui_request_digest(['room.question.display.v1', str(room_id), str(actor.user_id), "
        "str(target.period_id), str(assignment_id), str(wait.id), str(run.id), "
        "room_policy_semantic_digest(policy), "
        "service.digest([interrupt.interrupt_id, list(interrupt.namespace), interrupt.payload])])",
        "receipt_digests(actor.tenant_id, canonical, prohibit_original=True)",
    ),
    "services.room_answer_source.read_room_answer_slot": (
        "answer_source(db, actor, authz, room_id, assignment_id, wait_id)",
        "answer_secrets(db, source.target.assignment.agent_id, source.target.wait.conversation_id)",
        "await answer_secrets(db, current.target.assignment.agent_id, "
        "current.target.wait.conversation_id) != secrets",
        "current.slot.token != slot.token",
        "check_option_display(slot, source.policy, secrets)",
        "checked_message_text(source.policy, slot.prompt, direction='egress', secrets=secrets)",
    ),
    "services.room_answer_options.check_option_display": (
        "require_visible_options(slot, secrets)",
        "label != await checked_message_text(policy, label, direction='egress', secrets=secrets)",
    ),
    "services.room_timeline_answers.pending_wait_controls": (
        "read_room_answer_slot(db, actor, room_id=scope.room_id, "
        "assignment_id=target.assignment_id, wait_id=target.wait_id, authz=scope.authz)",
        "scope.assignment_id not in (None, target.assignment_id)",
        "pending_room_approval_tool(db, approval, actor, authz=scope.authz)",
        "(target.kind == 'connection') != (slot.kind == 'connection')",
        "_display(slot)",
        "WaitControls(can_decide=True, answer=answer if detail else None)",
    ),
}
