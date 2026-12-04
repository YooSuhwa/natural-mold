"""Authority handoffs for publishing a Room run's checked result and versioned files."""

HANDOFFS = frozenset(
    {
        "recover_room_results",
        "recover_room_result",
        "load_room_run_result_source",
        "enqueue_requested_result_file",
        "record_result_candidate",
        "read_generated_file",
        "record_generated_file",
        "read_assignment_file",
        "read_room_run_file",
        "write_room_run_file",
        "assignment_file_ids",
        "authorize_assignment_materials",
        "pin_instruction_files",
        "room_materials",
        "recheck_material_bytes",
        "recheck_locked_materials",
        "authorize_result_preview_source",
        "authorize_room_publish",
        "authorize_room_answer",
        "authorize_room_followup",
        "prepare_room_publish_access",
        "stage_file_object",
        "retain_staged_object",
        "checked_object_bytes",
        "current_room_result_is_public",
        "physical_output_eligible",
        "assignment_output_eligible",
        "sweep_unlinked_files",
        "pending_object_tenants",
        "orphan_attachment_gc_run",
        "room_file_object_key",
        "delete_room_file_object",
        "remove_company_files",
        "candidate_result_exists",
        "file_revoke_scope",
        "file_revoke_capability",
        "published_file_views",
        "attribution_version_id",
    }
)

ENTRIES = {
    # Capture the maximum audience at both admission boundaries. Recovery and projection
    # may narrow this audience after policy changes and revocation.
    "services.room_result_grade._public_input_policy": (
        "assignment",
        "_assignment_supplements supplement_id read_execution_text result_file_format_for_row "
        "_plan_input_version room_result_sources_public "
        "_fixed_agent_tree",
    ),
    "services.room_result_grade._private_model_input": (
        "assignment",
        "_assignment_supplements placement source_run_id delivery_run_id dispatched_run_id",
    ),
    "services.room_result_grade.assignment_output_eligible": ("assignment", "_public_input_policy"),
    "services.room_result_grade.physical_output_eligible": (
        "assignment",
        "room_output_public_eligible admission_policy_for_run _public_input_policy "
        "_private_model_input parent_run_id run_count",
    ),
    "services.room_result_grade.current_room_result_is_public": (
        "assignment",
        "room_output_public_eligible requester_user_id physical_output_eligible",
    ),
    "services.room_result_recovery.recover_room_results": (
        "dispatch",
        "room_text_commands_available _completed platform_session OrgContext _recover_one",
    ),
    "services.room_result_recovery._recover_one": ("dispatch", "recover_room_result"),
    "services.room_result_recovery._authorized": (
        "assignment",
        "_completed require_room_work_audience RoomRunDetailAudience member_period_id",
    ),
    "services.room_result_recovery.recover_room_result": (
        "journal",
        "_authorized admission_policy_for_run load_room_run_result_source checked_message_text "
        "lock_room_command recheck_room_policy current_room_result_is_public "
        "RoomAssignmentResult append_event enqueue_requested_result_file commit",
    ),
    "services.room_run_result_source.load_room_run_result_source": (
        "assignment",
        "room_run_source_query admission_policy_for_run read_journal_page "
        "_dispatched_replies _Answer collect_strict_history_secrets "
        "project_and_redact_protocol_data",
    ),
    "services.room_run_result_source.room_run_source_query": (
        "assignment",
        "RoomAssignmentRun RoomExecutionBinding ConversationRun ROOM_SOURCE",
    ),
    "services.room_run_result_source._dispatched_replies": (
        "assignment",
        "RoomSupplement assignment_id dispatched_run_id dispatched_model_call_id "
        "confirmed_reply_digest sequence_no",
    ),
    "services.room_run_result_source._Answer.begin": (
        "assignment",
        "seen calls run_id supplement_reply_digest popleft",
    ),
    "services.room_result_projection.authorize_result_preview_source": (
        "assignment",
        "_scope require_room_work_audience RoomRunDetailAudience member_period_id",
    ),
    "services.room_result_projection.authorize_result_preview": (
        "assignment",
        "authorize_result_preview_source authorize_assignment_detail refresh",
    ),
    "services.room_result_projection.read_room_result_event": (
        "assignment",
        "_load_result_source _project_result_source",
    ),
    "services.room_result_projection._load_result_source": (
        "assignment",
        "authorize_result_preview current_room_result_is_public require_room_work_audience "
        "RoomAssignmentSummaryAudience",
    ),
    "services.room_result_projection._project_result_source": (
        "assignment",
        "read_room_publication_policy checked_message_text",
    ),
    "services.room_result_commands.apply_room_publish": (
        "journal",
        "compare_digest _seal authorize_room_publish result_publishable "
        "recheck_room_policy append_event",
    ),
    "services.room_result_commands.prepare_room_publish": (
        "assignment",
        "authorize_room_publish result_publishable refresh checked_message_text _seal",
    ),
    "services.room_commands._authorize": (
        "assignment",
        "authorize_room_answer authorize_room_followup authorize_room_publish",
    ),
    "services.room_result_release_access._anchor": (
        "assignment",
        "authorize_result_preview_source load_current_room_message_source "
        "member_period_id ag_ui_request_digest digest",
    ),
    "services.room_result_release_access.prepare_room_publish_access": (
        "assignment",
        "read_room_publication_policy _anchor checked_message_text CheckedPublishAccess",
    ),
    "services.room_result_release_access.authorize_room_publish": (
        "assignment",
        "CheckedPublishAccess _anchor compare_digest room_command_held "
        "recheck_room_policy read_room_publication_policy",
    ),
    # An administrative lease identifies the result to inspect. The job still needs the
    # original requester's current authority and a sealed file before it can write.
    "services.room_generated_result.register_jobs": ("dispatch", "job:FILE_RESULT_JOB/_run"),
    "services.room_generated_result.enqueue_requested_result_file": (
        "dispatch",
        "result_file_format_for_row EnqueueRequest FILE_RESULT_JOB enqueue",
    ),
    "services.room_generated_result._run": (
        "assignment",
        "FILE_RESULT_JOB resolve_private_actor authorize_result_preview "
        "authorize_assignment_materials result_file_format_for_row inspect_room_file "
        "owns_lease record_result_candidate",
    ),
    "services.room_file_access.access_file_room": (
        "assignment",
        "authorize_room room_execution_period require_room_revocations_clear",
    ),
    "services.room_file_access.file_revoke_scope": (
        "assignment",
        "rooms_multiplayer access_file_room RoomFileRevokeCapability room_not_found",
    ),
    "services.room_file_access.RoomFileRevokeCapability.allows": (
        "assignment",
        "all_versions own_user_id approved_by",
    ),
    "services.room_file_access.file_revoke_capability": (
        "assignment",
        "file_revoke_scope RoomFileRevokeCapability",
    ),
    "services.room_file_attribution.published_file_views": (
        "assignment",
        "access_file_room load_room_authors _origins authorize_assignment_detail "
        "file_revoke_capability read_room_publication_policy allows approved_by",
    ),
    "services.room_file_attribution.attribution_version_id": (
        "assignment",
        "_origins room_not_found",
    ),
    "services.room_file_attribution._origins": (
        "assignment",
        "_original_id RoomCommandReceipt room_id org_id tenant_id receipt_id sha256 "
        "source_assignment_id approved_by",
    ),
    "services.room_file_publications.published_version": ("assignment", "visible_file"),
    "services.room_file_publications._public_views": (
        "assignment",
        "visible_file_ids published_file_views read_room_publication_policy _visible_versions",
    ),
    "services.room_file_access.inspect_stored_file": (
        "assignment",
        "retained_file_policy RoomFileObject checked_object_bytes inspect_room_file",
    ),
    "services.room_file_candidates.private_candidate": (
        "assignment",
        "candidate_result_exists require_room_work_audience RoomRunDetailAudience "
        "timeline_work_source authorize_assignment_materials retained_file_policy",
    ),
    "services.room_file_candidates.candidate_content": (
        "assignment",
        "private_candidate file_scope inspect_stored_file",
    ),
    "services.room_file_candidates._writer_scope": (
        "assignment",
        "recheck_room_execution current_run_fence lock_run_fence authorize_result_preview",
    ),
    "services.room_file_candidates._save_candidate.validate": (
        "assignment",
        "_writer_scope authorize_assignment_materials result_file_format_for_row "
        "require_checked_file",
    ),
    "services.room_file_candidates._save_candidate.validate_locked": (
        "assignment",
        "lock_room_command validate recheck_room_policy",
    ),
    "services.room_file_candidates._save_candidate": (
        "assignment",
        "validate validate_locked stage_file_object retain_staged_object RoomFileCandidate commit",
    ),
    "services.room_file_candidates.record_generated_file": (
        "assignment",
        "current_run_fence _save_candidate",
    ),
    "services.room_file_candidates.record_result_candidate": (
        "assignment",
        "RoomAssignmentResult _save_candidate",
    ),
    "services.room_file_candidates.read_generated_file": (
        "assignment",
        "recheck_room_execution RoomFileCandidate candidate_content",
    ),
    "agent_runtime.room_result_files.RoomResultFiles._load": (
        "assignment",
        "read_room_run_file _name _legacy_content",
    ),
    "agent_runtime.room_result_files.RoomResultFiles.awrite": (
        "assignment",
        "write_room_run_file _name PERMISSION_DENIED",
    ),
    "agent_runtime.room_result_files.RoomResultFiles.aedit": (
        "assignment",
        "_load write_room_run_file sha256 PERMISSION_DENIED",
    ),
    "conversation_gate.room_run_files.read_room_run_file": (
        "assignment",
        "read_generated_file inspect_room_file recheck_room_execution read_room_publication_policy",
    ),
    "conversation_gate.room_run_files.write_room_run_file": (
        "assignment",
        "read_room_publication_policy inspect_room_file record_generated_file",
    ),
    "services.room_file_materials.read_assignment_file": (
        "assignment",
        "recheck_room_execution assignment_file_ids file_content",
    ),
    "services.room_file_materials.assignment_file_ids": (
        "assignment",
        "room_not_found instruction_file_ids message_file_ids input_version instruction_version_id",
    ),
    "services.room_file_materials.instruction_file_ids": (
        "assignment",
        "RoomInstructionFile instruction_version_id tenant_id org_id room_id file_version_id",
    ),
    "services.room_file_materials.pin_instruction_files": (
        "journal",
        "authorize_message_files RoomInstructionFile add_all flush",
    ),
    "services.room_file_materials.visible_instruction_file_ids": (
        "assignment",
        "instruction_file_ids visible_file_ids",
    ),
    "services.room_file_materials.authorize_assignment_materials": (
        "assignment",
        "assignment_file_ids authorize_message_files",
    ),
    "services.room_file_materials.pin_assignment_files": (
        "assignment",
        "RoomAssignment message_file_ids authorize_assignment_materials",
    ),
    "services.room_file_materials.room_result_sources_public": (
        "assignment",
        "message_file_ids instruction_file_ids authorize_message_files",
    ),
    "conversation_gate.room_model_materials._version_ids": (
        "assignment",
        "RoomAssignment instruction_version_id INVALID_ADMISSION assignment_file_ids",
    ),
    "conversation_gate.room_model_materials.room_materials": (
        "assignment",
        "tenant_session _version_ids read_room_text_policy read_assignment_file "
        "_digest HumanMessage _MaterialSend",
    ),
    "conversation_gate.room_model_materials.recheck_material_bytes": (
        "assignment",
        "_sending read_assignment_file _digest INVALID_ADMISSION",
    ),
    "conversation_gate.room_model_materials.recheck_locked_materials": (
        "assignment",
        "_sending recheck_room_policy RoomFileVersion revoked_at _version_ids INVALID_ADMISSION",
    ),
    "conversation_gate.model_middleware._TextProvider.awrap_model_call": (
        "assignment",
        "_room_send _send",
    ),
    "conversation_gate.model_middleware._TextProvider._room_send": (
        "assignment",
        "room_materials _guard_materials with_materials _send",
    ),
    "conversation_gate.model_middleware._RoomTextProvider.awrap_model_call": (
        "assignment",
        "_register_receiver room_supplements _room_send confirm_supplement_reply INVALID_ADMISSION",
    ),
    "services.room_file_materials.result_file_format_for_assignment": (
        "assignment",
        "recheck_room_execution result_file_format_for_row",
    ),
    "services.room_file_objects.stage_file_object": (
        "assignment",
        "before_put commit retain_staged_object _put_checked checked_object_bytes "
        "_discard_unlinked",
    ),
    "services.room_file_objects._put_checked": (
        "assignment",
        "create_task put_bytes shield CancelledError done",
    ),
    "services.room_file_objects.object_key": ("assignment", "room_file_object_key"),
    "services.room_file_objects.retain_staged_object": ("assignment", "_lock_lease room_not_found"),
    "scheduler.orphan_attachment_gc_run": (
        "terminal",
        "platform_session pending_object_tenants tenant_session SessionTenant sweep_unlinked_files",
    ),
    "services.room_file_objects.pending_object_tenants": (
        "terminal",
        "RoomFileObject tenant_id cleanup_after _unlinked _has_result_table "
        "candidate_result_exists",
    ),
    "services.room_file_objects._release_missing_sources": (
        "terminal",
        "_has_result_table candidate_result_exists tenant_id with_for_update delete "
        "object_id RoomFileObject update commit",
    ),
    "services.room_file_objects.candidate_result_exists": (
        "terminal",
        "RoomAssignmentResult RoomFileCandidate room_id tenant_id org_id "
        "request_id assignment_id run_id conversation_id",
    ),
    "services.room_file_objects.sweep_unlinked_files": (
        "terminal",
        "_release_missing_sources RoomFileObject tenant_id cleanup_after _unlinked "
        "_discard_unlinked",
    ),
    "services.room_file_objects._lock_lease": (
        "terminal",
        "RoomFileObject tenant_id with_for_update",
    ),
    "services.room_file_objects._discard_unlinked": (
        "terminal",
        "_lock_lease _unlinked delete_room_file_object delete commit",
    ),
    "services.platform.tenant_purge_rows.delete_company": (
        "terminal",
        "_guard company_files files_to_json TenantPurge _finish_rows commit",
    ),
    "services.platform.tenant_files.company_files": ("terminal", "RoomFileObject room_objects"),
    "services.platform.tenant_purge.finish_cleanup": (
        "terminal",
        "TenantPurge files_from_json remove_company_files commit",
    ),
    "services.platform.tenant_files.files_from_json": ("terminal", "UUID CompanyFiles rows"),
    "services.platform.tenant_files.remove_company_files": (
        "terminal",
        "room_objects delete_room_file_object get_object_store",
    ),
    "storage.object_store.delete_room_file_object": (
        "terminal",
        "room_file_object_key LocalObjectStore resolve remove_partials delete",
    ),
    "services.room_file_publications._prior": (
        "journal",
        "access_file_room private_candidate lookup_command _replay",
    ),
    "routers.room_files.register": (
        "journal",
        "access_file_room stream register_file received_member_period_id",
    ),
    "services.room_file_publications.register_file": (
        "journal",
        "_prior inspect_room_file _store_publication received_member_period_id "
        "app.services.room_file_publications.published_version",
    ),
    "services.room_file_publications.publish_candidate": (
        "journal",
        "_prior read_room_text_policy candidate_content _store_publication "
        "app.services.room_file_publications.published_version",
    ),
    "services.room_file_names.rename_file": (
        "journal",
        "_prior _published _next_version file_content access_file_room inspect_room_file "
        "_store_publication app.services.room_file_publications.published_version",
    ),
    "routers.room_files.rename": (
        "journal",
        "rename_file",
    ),
    "services.room_file_publications._next_version": (
        "journal",
        "_visible_versions expected_version lookup_command _changed",
    ),
    "services.room_file_publications._store_publication": (
        "journal",
        "stage_file_object retain_staged_object validate claim_command RoomFilePublication "
        "append_event finish_command commit",
    ),
    "services.room_file_publications._store_publication.validate": (
        "assignment",
        "lock_room_command access_file_room require_checked_file recheck_room_policy "
        "private_candidate _published attribution_version_id _next_version",
    ),
    "services.room_file_publications.revoke_file": (
        "journal",
        "lock_room_command file_revoke_scope allows approved_by claim_command "
        "append_event finish_command commit",
    ),
    "services.room_file_publications.file_content": (
        "assignment",
        "access_file_room _published inspect_stored_file",
    ),
}

FORWARDED = {
    "services.room_result_grade._public_input_policy": (
        "_plan_input_version(db, assignment, request)",
        "read_execution_text(db, message, version)",
        "room_result_sources_public(db, actor, room_id=assignment.room_id, message_id=message.id, "
        "message_version=version, "
        "instruction_version_id=assignment.instruction_version_id)",
    ),
    "services.room_result_grade._plan_input_version": (
        "handoff_command(db, assignment)",
        "checked_step(request, receipt)",
        "resolve_public_result_reply(db, actor, request.room_id, ref.result_id, authz=current_authz())",
        "expected[0] != str(receipt.expected_assignment_id)",
    ),
    "services.room_result_grade.current_room_result_is_public": (
        "run.user_id != request.requester_user_id",
        "physical_output_eligible(db, assignment, request, run, "
        "before_number=physical.request_run_number)",
    ),
    "services.room_result_grade.physical_output_eligible": (
        "_private_model_input(db, assignment, run.id)",
        "_private_model_input(db, predecessor, previous_id)",
        "_public_input_policy(db, predecessor, request)",
    ),
    "services.room_result_grade._private_model_input": (
        "supplement.source_run_id == run_id",
        "supplement.delivery_run_id == run_id",
        "supplement.dispatched_run_id == run_id",
    ),
    "services.room_run_result_source.load_room_run_result_source": (
        "room_run_source_query(run_id, assignment_id)",
        "_dispatched_replies(db, run_id=run_id, assignment_id=assignment_id)",
        "_Answer(run_id=run_id, calls=calls)",
    ),
    "services.room_run_result_source.room_run_source_query": (
        "link.assignment_id == assignment_id",
        "link.run_id == run_id",
        "bound.conversation_id == chat.id",
        "bound.requester_user_id == chat.user_id",
    ),
    "services.room_run_result_source._dispatched_replies": (
        "row.assignment_id == assignment_id",
        "row.dispatched_run_id == run_id",
        "select(row.dispatched_model_call_id, row.confirmed_reply_digest)",
    ),
    "services.room_run_result_source._Answer.begin": (
        "supplement_reply_digest(self.run_id, call, identity) == expected",
        "identity in self.seen",
    ),
    "services.room_result_recovery._authorized": (
        "RoomRunDetailAudience(request.id, assignment.id, run.id)",
        "grant.member_period_id != request.member_period_id",
    ),
    "services.room_result_recovery.recover_room_result": (
        "_authorized(db, actor, run_id)",
        "checked_message_text(policy, source.body, direction='egress')",
        "MessageEvent.id == source.trace_id",
        "enqueue_requested_result_file(db, actor, result=result, assignment=assignment)",
    ),
    "services.room_result_projection.authorize_result_preview_source": (
        "RoomRequest.requester_user_id == actor.user_id",
        "RoomRunDetailAudience(request.id, assignment.id, result.run_id)",
        "grant.member_period_id != request.member_period_id",
    ),
    "services.room_result_projection.authorize_result_preview": (
        "authorize_result_preview_source(db, actor, room_id, assignment_id, result_id, "
        "authz=authz)",
        "authorize_assignment_detail(db, actor, room_id, assignment_id, authz or current_authz())",
        "db.refresh(source[0], attribute_names=['body'])",
    ),
    "services.room_result_commands.apply_room_publish": (
        "receipt.member_period_id != request.member_period_id",
        "authorize_room_publish(db, actor, authz, room_id, command, checked)",
    ),
    "services.room_result_release_access._anchor": (
        "authorize_result_preview_source(db, actor, room_id, command.assignment_id, "
        "command.result_id, authz=authz)",
        "load_current_room_message_source(db, tenant_id=actor.tenant_id, org_id=actor.org_id, "
        "room_id=room_id, message_id=request.message_id, assignment_id=assignment.id)",
    ),
    "services.room_commands._authorize": (
        "authorize_room_answer(db, actor, authz, room_id, command, checked=refs.answer)",
        "authorize_room_followup(db, actor, authz, room_id, command)",
        "authorize_room_publish(db, actor, authz, room_id, command, refs.publish)",
    ),
    "services.platform.tenant_files.remove_company_files": (
        "delete_room_file_object(get_object_store(), tenant_id=tenant_id, "
        "room_id=room_id, object_id=object_id)",
    ),
    "storage.object_store.delete_room_file_object": (
        "room_file_object_key(tenant_id, room_id, object_id)",
    ),
    "scheduler.orphan_attachment_gc_run": (
        "tenant_session(SessionTenant(tenant_id), maker=async_session)",
        "sweep_unlinked_files(db, tenant_id=tenant_id)",
    ),
    "services.platform.tenant_files.company_files": ("RoomFileObject.tenant_id == tenant_id",),
    "services.platform.tenant_purge.finish_cleanup": (
        "db.get(TenantPurge, tenant_id)",
        "remove_company_files(files_from_json(cleanup.get('files', {})), tenant_id=tenant_id)",
    ),
    "services.room_file_objects.sweep_unlinked_files": (
        "RoomFileObject.tenant_id == tenant_id",
        "_discard_unlinked(db, tenant_id, item_id)",
    ),
    "services.room_file_objects._lock_lease": ("RoomFileObject.tenant_id == tenant_id",),
    "services.room_file_objects._release_missing_sources": (
        "RoomFileCandidate.tenant_id == tenant_id",
        "RoomFileObject.tenant_id == tenant_id",
    ),
    "services.room_file_objects._put_checked": (
        "get_object_store().put_bytes(key, checked.content, content_type=checked.media_type)",
        "asyncio.shield(write)",
    ),
    "services.room_file_objects._discard_unlinked": (
        "_lock_lease(db, tenant_id, item_id)",
        "delete_room_file_object(get_object_store(), tenant_id=tenant_id, "
        "room_id=row.room_id, object_id=row.id)",
    ),
    "services.room_generated_result._run": (
        "Job.id == context.job_id",
        "Job.tenant_id == context.tenant_id",
        "authorize_result_preview(db, actor, result.room_id, assignment.id, result.id)",
        "authorize_assignment_materials(db, actor, assignment=assignment)",
        "record_result_candidate(db, actor, result_id=result_id, checked=checked)",
    ),
    "services.room_file_candidates._writer_scope": (
        "(fence.run_id, fence.conversation_id) != (run_id, actor.conversation_id)",
        "authorize_result_preview(db, actor, assignment.room_id, assignment.id, result.id)",
    ),
    "services.room_file_candidates.read_generated_file": (
        "RoomFileCandidate.task_id == context.task_id",
        "RoomFileCandidate.member_period_id == context.member_period_id",
        "candidate_content(db, context, room_id=context.room_id, version_id=row.id)",
    ),
    "agent_runtime.room_result_files.RoomResultFiles._load": (
        "read_room_run_file(self.context, self._name(path), legacy_content=self._legacy_content)",
    ),
    "agent_runtime.room_result_files.RoomResultFiles.aedit": (
        "write_room_run_file(self.context, self._name(file_path), text, "
        "previous=hashlib.sha256(prior).hexdigest())",
    ),
    "conversation_gate.room_run_files.read_room_run_file": (
        "read_generated_file(db, ctx, safe_filename=filename)",
    ),
    "conversation_gate.room_run_files.write_room_run_file": (
        "record_generated_file(db, ctx, checked=checked, expected_sha256=previous)",
    ),
    "services.room_file_materials.read_assignment_file": (
        "assignment_file_ids(db, context, assignment=assignment)",
        "file_content(db, context, room_id=context.room_id, version_id=version_id, reference=True)",
    ),
    "services.room_file_materials.assignment_file_ids": (
        "(assignment.org_id, assignment.tenant_id) != (actor.org_id, actor.tenant_id)",
        "instruction_file_ids(db, tenant_id=actor.tenant_id, org_id=actor.org_id, "
        "room_id=assignment.room_id, instruction_version_id=assignment.instruction_version_id)",
        "message_file_ids(db, actor, room_id=assignment.room_id, "
        "message_id=assignment.input_message_id, message_version=assignment.input_version)",
    ),
    "services.room_file_materials.instruction_file_ids": (
        "RoomInstructionFile.tenant_id == tenant_id",
        "RoomInstructionFile.org_id == org_id",
        "RoomInstructionFile.room_id == room_id",
        "RoomInstructionFile.instruction_version_id == instruction_version_id",
    ),
    "services.room_file_materials.pin_instruction_files": (
        "authorize_message_files(db, actor, room_id=room_id, "
        "file_version_ids=file_version_ids, authz=authz)",
        "RoomInstructionFile(room_id=room_id, tenant_id=actor.tenant_id, org_id=actor.org_id, "
        "instruction_version_id=instruction_version_id, file_version_id=version)",
    ),
    "conversation_gate.room_model_materials._version_ids": (
        "db.get(RoomAssignment, room.assignment_id, populate_existing=True)",
        "(assignment.room_id, assignment.instruction_version_id) != "
        "(room.room_id, room.instruction_version_id)",
        "assignment_file_ids(db, room, assignment=assignment)",
    ),
    "conversation_gate.room_model_materials.room_materials": (
        "read_assignment_file(db, room, version_id=version_id)",
        "read_room_text_policy(db, room.tenant_id)",
    ),
    "conversation_gate.room_model_materials.recheck_material_bytes": (
        "pending.room != room",
        "read_assignment_file(db, room, version_id=version_id)",
    ),
    "conversation_gate.room_model_materials.recheck_locked_materials": (
        "recheck_room_policy(db, room.tenant_id, pending.policy)",
        "RoomFileVersion.room_id == room.room_id",
        "await _version_ids(db, room) != ids",
    ),
    "conversation_gate.model_middleware._TextProvider.awrap_model_call": (
        "self._room_send(self.room, request, handler)",
    ),
    "conversation_gate.model_middleware._TextProvider._room_send": (
        "room_materials(room, self.policy)",
        "with_materials(request, documents)",
        "self._send(prompt, handler, call_id=call_id)",
    ),
    "conversation_gate.model_middleware._RoomTextProvider.awrap_model_call": (
        "room_supplements(room, self.policy, answered=answered, call_id=call_id)",
        "self._room_send(room, request, handler, supplements=rows, call_id=call_id)",
        "confirm_supplement_reply(room, call_id=call_id, reply_id=reply.id)",
    ),
    "services.room_file_publications._store_publication.validate": (
        "period != initial_period",
        "private_candidate(db, actor, room_id=room_id, version_id=cmd.candidate_id, authz=authz)",
        "_published(db, actor, room_id, cmd.rename_source_id)",
        "attribution_version_id(db, actor, version=source, publication=original)",
        "_next_version(db, actor, room_id, cmd, period, policy)",
    ),
    "services.room_file_names.rename_file": (
        "file_content(db, actor, room_id=room_id, version_id=version_id, authz=authz)",
        "file_scope(actor, room_id, 'rename', command.id)",
        "current_period != period",
        "_store_publication(db, actor, room_id, command, checked, period, authz)",
        "published_version(db, actor, room_id=room_id, version_id=saved.id, authz=authz)",
        "published_version(db, actor, room_id=room_id, version_id=view.id, authz=authz)",
    ),
    "services.room_file_attribution._origins": (
        "version.file_id == file.file_id",
        "version.version <= file.version",
        "publication.sha256 == record.sha256",
        "receipt.actor_user_id == publication.approved_by",
    ),
    "services.room_file_publications._prior": ("received_member_period_id != period",),
    "services.room_file_access.file_revoke_scope": (
        "access_file_room(db, actor, room_id, 'can_revoke', authz=service)",
        "access_file_room(db, actor, room_id, 'can_view', authz=service)",
        "room.user_id != actor.user_id",
        "RoomFileRevokeCapability(own_user_id=actor.user_id)",
    ),
    "services.room_file_access.RoomFileRevokeCapability.allows": (
        "self.all_versions or self.own_user_id == approved_by",
    ),
    "services.room_file_attribution.published_file_views": (
        "file_revoke_capability(db, actor, room_id, authz=service)",
        "revoke.allows(record.approved_by)",
        "current_period != period",
    ),
    "services.room_file_publications._public_views": (
        "visible_file_ids(db, actor, room_id=room_id, "
        "version_ids={file.id for file, _ in pairs}, authz=authz)",
        "published_file_views(db, actor, room_id=room_id, pairs=selected, authz=authz)",
        "_visible_versions(actor, room_id, policy)",
        "RoomFileVersion.id.in_([view.id for view in views])",
        "view.id in remaining",
    ),
    "services.room_file_publications._next_version": (
        "_visible_versions(actor, room_id, policy)",
        "lookup_command(db, actor, room_id=room_id, command_id=cmd.id, "
        "operation=cmd.operation, payload=cmd.payload, member_period_id=period)",
    ),
    "services.room_file_publications.revoke_file": (
        "file_revoke_scope(db, actor, room_id, authz=authz)",
        "capability.allows(pair[1].approved_by)",
        "claim_command(db, actor, room_id=room_id, command_id=command_id, "
        "operation='room_revoke_file', payload={'version_id': str(version_id)}, "
        "member_period_id=period)",
    ),
    "services.room_file_publications.register_file": (
        "_prior(db, actor, room_id, cmd, authz, "
        "received_member_period_id=received_member_period_id)",
        "_store_publication(db, actor, room_id, cmd, checked, period, authz)",
        "published_version(db, actor, room_id=room_id, version_id=prior.id, authz=authz)",
        "published_version(db, actor, room_id=room_id, version_id=saved.id, authz=authz)",
    ),
    "services.room_file_publications.publish_candidate": (
        "candidate_content(db, actor, room_id=room_id, version_id=candidate_id, "
        "publishing=True, authz=authz)",
        "published_version(db, actor, room_id=room_id, version_id=prior.id, authz=authz)",
        "published_version(db, actor, room_id=room_id, version_id=saved.id, authz=authz)",
    ),
}
