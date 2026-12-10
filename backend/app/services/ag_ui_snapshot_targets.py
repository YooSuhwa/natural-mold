"""Batch the read proof for finished root chat runs without resource bindings."""

from collections.abc import Iterable, Mapping
from itertools import batched
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import raiseload

from app.agent_runtime.ag_ui_v1 import AG_UI_PROJECTION_VERSION, ChildVisibility
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.conversation_scope import conversation_read_predicate
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.models.conversation import Conversation
from app.models.conversation_artifact import ConversationArtifact
from app.models.conversation_child_task import ConversationChildTask
from app.models.conversation_run import ConversationRun
from app.models.mcp_app_invocation import McpAppInvocationBinding
from app.services.ag_ui_commands import load_snapshot_bound_runs
from app.services.ag_ui_read_target import ReadTarget, cursor_scope_for, resolve_web_read_policy
from app.services.child_tasks_api import allow_legacy_child_details

_BATCH_SIZE = 128
_EMPTY = frozenset()


async def load_completed_root_targets(
    db: AsyncSession,
    conversation: Conversation,
    context: OrgContext,
    runs: Iterable[ConversationRun],
    public_ids: Mapping[UUID, str],
) -> dict[UUID, ReadTarget]:
    """Use the scoped root run and receipt when no per-run delegation needs checking.

    The caller checks this proof again before exposing the snapshot. Runs with
    children, files, widgets, non-native receipts or other sources use the full
    resolver and its per-page authorization.
    """
    if conversation.source != "ui" or conversation.agent_lifecycle_state == "purged":
        return {}
    conversation_scope = conversation_read_predicate(conversation.id, context)
    if conversation_scope is None:
        return {}
    candidates = [
        run.id
        for run in runs
        if run.status == "completed"
        and not run.is_active
        and run.source in ("start", "chat")
        and run.run_source == "CHAT"
        and run.parent_run_id is None
    ]
    if not candidates:
        return {}

    run = ConversationRun
    task = ConversationChildTask
    stmt = (
        select(run)
        .where(
            run.conversation_id == conversation.id,
            run.status == "completed",
            run.is_active.is_(False),
            run.source.in_(("start", "chat")),
            run.run_source == "CHAT",
            run.parent_run_id.is_(None),
            conversation_scope,
            private_run_predicate(context),
            private_scope_predicate(run, context),
            ~select(task.id)
            .where(or_(task.run_id == run.id, task.current_run_id == run.id))
            .exists(),
            ~select(McpAppInvocationBinding.id)
            .where(McpAppInvocationBinding.run_id == run.id)
            .exists(),
        )
        .options(raiseload(run.metrics))
        .execution_options(autoflush=False, populate_existing=True)
    )
    visibility = ChildVisibility(
        await allow_legacy_child_details(db, conversation, context), _EMPTY, _EMPTY
    )
    targets = {}
    web_conversation, output_policy = await resolve_web_read_policy(db, conversation, context)
    for page in batched(candidates, _BATCH_SIZE):
        artifacts = await db.scalars(
            select(ConversationArtifact.assistant_msg_id).where(
                ConversationArtifact.conversation_id == conversation.id,
                ConversationArtifact.assistant_msg_id.in_([str(item) for item in page]),
                ConversationArtifact.status != "deleted",
            )
        )
        runs_with_artifacts = set(artifacts)
        eligible = list(
            await db.scalars(
                stmt.where(
                    run.id.in_([item for item in page if str(item) not in runs_with_artifacts])
                )
            )
        )
        bindings = await load_snapshot_bound_runs(
            db, context, conversation.id, [r.id for r in eligible]
        )
        for row in eligible:
            receipt = bindings.get(row.id)
            if (
                receipt is None
                or receipt.public_run_id != public_ids[row.id]
                or receipt.projection_version != AG_UI_PROJECTION_VERSION
            ):
                continue
            scope = cursor_scope_for(
                conversation,
                receipt.public_run_id,
                row.id,
                receipt.projection_version,
                receipt.checkpoint_id,
                visibility,
                _EMPTY,
                None,
                (),
                output_policy=output_policy,
            )
            targets[row.id] = ReadTarget(
                public_id=receipt.public_run_id,
                run=row,
                input_id=receipt.input_id,
                input_status=receipt.input_status,
                position=receipt.position,
                revision=receipt.revision,
                version=receipt.projection_version,
                parent_public_id=None,
                scope=scope,
                visibility=visibility,
                artifacts=_EMPTY,
                output_policy=output_policy,
                web_conversation=web_conversation,
            )
    return targets
