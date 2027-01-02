"""Resolve a public run using its owning conversation and current read permissions."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import asdict, dataclass, replace

import meteorjson
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.ag_ui_v1 import AG_UI_PROJECTION_VERSION, ChildVisibility
from app.agent_runtime.ag_ui_v1_issuance import ToolContinuation
from app.authz.org_context import OrgContext
from app.conversation_gate.policy import GatePolicy, current_web_content_policy
from app.conversation_runs.sources import web_input_path
from app.error_codes import resume_not_found
from app.exceptions import ConflictError
from app.models.agent import Agent
from app.models.conversation import INDEPENDENT_JOB_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.services.ag_ui_attachment_access import readable_artifact_versions
from app.services.ag_ui_commands import load_public_run_id, load_run_binding
from app.services.ag_ui_read_access import load_child_visibility, require_read_run
from app.services.ag_ui_read_cursor import CursorScope
from app.services.ag_ui_read_pending import (
    constrain_legacy_child_visibility,
    show_waiting_general_purpose,
)
from app.services.ag_ui_spawn_parent import spawned_parent_public_id
from app.services.ag_ui_tool_continuations import ContinuationCache, read_tool_continuations
from app.services.ag_ui_widget_access import readable_widget_bindings
from app.services.returned_turns import TeamCheck


def snapshot_required() -> ConflictError:
    return ConflictError("AG_UI_SNAPSHOT_REQUIRED", "현재 대화 스냅샷을 다시 읽어 주세요.")


@dataclass(frozen=True, slots=True)
class ReadTarget:
    public_id: str
    run: ConversationRun | None
    input_id: uuid.UUID | None
    input_status: str | None
    position: int | None
    revision: int | None
    version: str
    parent_public_id: str | None
    scope: CursorScope
    visibility: ChildVisibility
    artifacts: frozenset[tuple[str, str]]
    widget_bindings: frozenset[tuple[str, str]] = frozenset()
    delegated: bool = False
    tool_continuations: tuple[ToolContinuation, ...] = ()
    output_policy: GatePolicy | None = None
    web_conversation: bool = False


async def resolve_web_read_policy(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> tuple[bool, GatePolicy | None]:
    """Distinguish an unpublished web chat from a path outside the rollout."""
    if conversation.source not in {"ui", "draft"}:
        return False, None
    if conversation.tenant_id != context.tenant_id or conversation.org_id != context.org_id:
        raise resume_not_found()
    if conversation.agent_id is not None:
        profile = await db.scalar(
            select(Agent.runtime_profile).where(Agent.id == conversation.agent_id)
        )
        if profile is not None and web_input_path(conversation.source, profile) != "web_ingress":
            return False, None
    policy = await current_web_content_policy(db, context.tenant_id)
    return True, policy and replace(policy, own_chat=conversation.id)


async def conversation_output_policy(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> GatePolicy | None:
    _, policy = await resolve_web_read_policy(db, conversation, context)
    return policy


def cursor_scope_for(
    conversation: Conversation,
    public_id: str,
    run_id: uuid.UUID | None,
    version: str,
    start_checkpoint: str | None,
    visibility: ChildVisibility,
    artifacts: frozenset[tuple[str, str]],
    parent_id: str | None,
    tool_continuations: tuple[ToolContinuation, ...],
    widget_bindings: frozenset[tuple[str, str]] = frozenset(),
    output_policy: GatePolicy | None = None,
) -> CursorScope:
    branch = meteorjson.dumps([start_checkpoint, conversation.active_branch_checkpoint_id])
    grants = [
        visibility.allow_legacy_details,
        sorted(visibility.tool_call_ids),
        sorted(visibility.namespaces),
        sorted(visibility.bindings),
        sorted(artifacts),
        parent_id,
        [asdict(call) for call in sorted(tool_continuations, key=lambda item: item.public_id)],
    ]
    if visibility.historical_bindings:
        grants.append(sorted(visibility.historical_bindings))
    if widget_bindings:
        grants.append(sorted(widget_bindings))
    access = meteorjson.dumps(grants)
    return CursorScope(
        thread_id=str(conversation.id),
        public_run_id=public_id,
        physical_run_id=str(run_id) if run_id else None,
        projection_version=version,
        branch_key=hashlib.sha256(branch).hexdigest(),
        visibility_key=hashlib.sha256(access).hexdigest(),
        output_policy_version=(
            output_policy.version
            if output_policy is not None and output_policy.mode != "off"
            else None
        ),
    )


async def resolve_read_target(
    db: AsyncSession,
    conversation: Conversation,
    context: OrgContext,
    public_id: str,
    *,
    continuation_cache: ContinuationCache | None = None,
) -> ReadTarget:
    binding = await load_run_binding(db, context, conversation.id, public_id)
    if binding is not None:
        physical_id = binding.run_id
        version = binding.projection_version
        checkpoint_id = binding.checkpoint_id
    else:
        try:
            physical_id = uuid.UUID(public_id)
        except ValueError as exc:
            raise resume_not_found() from exc
        if str(physical_id) != public_id:
            raise resume_not_found()
        canonical = await load_public_run_id(db, context, conversation.id, physical_id)
        if canonical is not None and canonical != public_id:
            raise resume_not_found()
        version, checkpoint_id = AG_UI_PROJECTION_VERSION, None

    if version != AG_UI_PROJECTION_VERSION:
        raise snapshot_required()
    run = None
    parent_id = None
    tool_continuations: tuple[ToolContinuation, ...] = ()
    visibility = ChildVisibility(
        allow_legacy_details=False, tool_call_ids=frozenset(), namespaces=frozenset()
    )
    artifacts: frozenset[tuple[str, str]] = frozenset()
    widget_bindings: frozenset[tuple[str, str]] = frozenset()
    if physical_id is not None:
        team = continuation_cache.team if continuation_cache is not None else TeamCheck()
        run = await require_read_run(
            db, conversation=conversation, context=context, run_id=physical_id, team=team
        )
        visibility = await load_child_visibility(db, conversation, context, physical_id)
        if visibility.allow_legacy_details and run.status == "interrupted":
            visibility = await constrain_legacy_child_visibility(
                db,
                conversation,
                context,
                run,
                visibility,
                continuation_cache.non_delegating if continuation_cache is not None else None,
            )
        visibility = await show_waiting_general_purpose(db, conversation, context, run, visibility)
        artifacts = await readable_artifact_versions(
            db, context=context, conversation_id=conversation.id, run_id=physical_id
        )
        widget_bindings = await readable_widget_bindings(
            db, conversation=conversation, context=context, run=run
        )
        if binding is None and isinstance(run.metadata_json, dict):
            checkpoint = run.metadata_json.get("checkpoint_id")
            if isinstance(checkpoint, str):
                checkpoint_id = checkpoint
        if conversation.source == INDEPENDENT_JOB_SOURCE and run.source == "start":
            parent_id = await spawned_parent_public_id(db, conversation, context, run)
            if parent_id is None:
                await require_read_run(
                    db, conversation=conversation, context=context, run_id=run.id, team=team
                )
        if run.source == "resume":
            tool_continuations = await read_tool_continuations(
                db,
                conversation=conversation,
                context=context,
                run=run,
                checkpoint_id=checkpoint_id,
                cache=continuation_cache,
            )
    web_conversation, output_policy = await resolve_web_read_policy(db, conversation, context)
    return ReadTarget(
        public_id=public_id,
        run=run,
        input_id=binding.input_id if binding else None,
        input_status=binding.input_status if binding else None,
        position=binding.position if binding else None,
        revision=binding.revision if binding else None,
        version=version,
        parent_public_id=parent_id,
        scope=cursor_scope_for(
            conversation,
            public_id,
            physical_id,
            version,
            checkpoint_id,
            visibility,
            artifacts,
            parent_id,
            tool_continuations,
            widget_bindings,
            output_policy,
        ),
        output_policy=output_policy,
        web_conversation=web_conversation,
        widget_bindings=widget_bindings,
        artifacts=artifacts,
        delegated=conversation.source == INDEPENDENT_JOB_SOURCE,
        visibility=visibility,
        tool_continuations=tool_continuations,
    )
