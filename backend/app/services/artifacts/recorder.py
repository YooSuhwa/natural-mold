"""Artifact delta recording (BE-S8 split).

Streaming hot path: output-dir snapshots, delta diffing, changed-file ingest
into ``conversation_artifacts``/``artifact_versions``, and per-run finalize/
link maintenance. Called by the conversation stream service after each tool
result.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.artifact_scope import validated_artifact_conversation
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.error_codes import conversation_not_found
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.services.artifact_storage import ArtifactStorageBackend, get_artifact_storage_backend
from app.services.artifacts.run_links import (
    finalize_artifacts_for_run as finalize_artifacts_for_run,
)
from app.services.artifacts.run_links import (
    link_artifacts_to_messages as link_artifacts_to_messages,
)
from app.services.artifacts.snapshots import (
    ArtifactDelta as ArtifactDelta,
)
from app.services.artifacts.snapshots import (
    ArtifactFileState as ArtifactFileState,
)
from app.services.artifacts.snapshots import (
    ArtifactSnapshot as ArtifactSnapshot,
)
from app.services.artifacts.snapshots import (
    _state_matches_stat as _state_matches_stat,
)
from app.services.artifacts.snapshots import (
    _states_have_same_metadata as _states_have_same_metadata,
)
from app.services.artifacts.snapshots import (
    diff_snapshots as diff_snapshots,
)
from app.services.artifacts.snapshots import (
    snapshot_output_dir as snapshot_output_dir,
)
from app.services.artifacts.summary import (
    FileEventOperation,
    _file_event_payload,
    _summary_from_artifact,
)
from app.services.conversation_run_fence import RunFence, current_run_fence, lock_run_fence
from app.services.document_generation import (
    generation_receipt,
    recover_pending,
    validate_document_output,
)
from app.services.document_studio import sources

ARTIFACT_SOURCE_TOOL_NAMES = frozenset({"execute_in_skill", "write_file", "edit_file"})


@dataclass(frozen=True)
class ArtifactRuntimeContext:
    conversation_id: uuid.UUID
    org_context: OrgContext
    agent_id: uuid.UUID
    assistant_msg_id: str
    output_dir: Path
    source_tool_name: str = "execute_in_skill"
    branch_checkpoint_id: str | None = None
    linked_message_ids: list[str] | None = None


class ArtifactDeltaRecorder:
    def __init__(
        self,
        *,
        session_factory: Callable[[], AsyncSession],
        context: ArtifactRuntimeContext,
        storage: ArtifactStorageBackend | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.context = context
        self.storage = storage or get_artifact_storage_backend()
        self._snapshot = ArtifactSnapshot(files={})
        self._fence = current_run_fence()
        self._announced: set[uuid.UUID] = set()

    async def prepare(self) -> None:
        async with self.session_factory() as db:
            await validated_artifact_conversation(
                db, self.context.conversation_id, self.context.org_context
            )
        snapshot = await snapshot_output_dir(self.context.output_dir, hash_files=False)
        self._snapshot = await asyncio.to_thread(
            recover_pending, snapshot, self.context.assistant_msg_id
        )

    async def _chat_exports(self, skill_call_id: str | None = None) -> list[dict[str, object]]:
        context = self.context
        async with self.session_factory() as db:
            await _validate_target(db, context, self._fence)
            if skill_call_id:
                from app.models.skill_execution import SkillPlan, SkillPlanRun

                plan = await db.scalar(
                    select(SkillPlan)
                    .join(SkillPlanRun, SkillPlanRun.plan_id == SkillPlan.plan_id)
                    .where(
                        SkillPlanRun.run_id == uuid.UUID(context.assistant_msg_id),
                        SkillPlanRun.call_id == skill_call_id,
                        SkillPlan.call_id == skill_call_id,
                        SkillPlan.state == "completed",
                        SkillPlan.conversation_id == context.conversation_id,
                        SkillPlan.tenant_id == context.org_context.tenant_id,
                        SkillPlan.org_id == context.org_context.org_id,
                        SkillPlan.user_id == context.org_context.user_id,
                    )
                )
                if not plan:
                    return []
            files = await db.scalars(
                select(ConversationArtifact)
                .where(
                    private_scope_predicate(ConversationArtifact, context.org_context),
                    ConversationArtifact.conversation_id == context.conversation_id,
                    ConversationArtifact.assistant_msg_id == context.assistant_msg_id,
                    ConversationArtifact.agent_id == context.agent_id,
                    ConversationArtifact.status == "ready",
                    (ConversationArtifact.source_tool_name == "execute_in_skill")
                    & (ConversationArtifact.tool_call_id == skill_call_id)
                    if skill_call_id
                    else (ConversationArtifact.source_tool_name == "export_saved_pdf")
                    & (ConversationArtifact.extension == "pdf"),
                )
                .order_by(ConversationArtifact.created_at, ConversationArtifact.id)
            )
            summaries = [
                await _summary_from_artifact(db, item)
                for item in files
                if item.id not in self._announced
                and (
                    not skill_call_id
                    or (
                        (item.metadata_json or {}).get("skill_plan_digest") == plan.plan_digest
                        and item.metadata_json.get("skill_version_id")
                        == str(item.current_version_id)
                        and item.metadata_json.get("skill_sha256") == item.sha256
                    )
                )
            ]
            events = [
                _file_event_payload("created", item).model_dump(mode="json") for item in summaries
            ]
            self._announced.update(item.id for item in summaries)
            return events

    async def collect_after_tool_result(
        self,
        *,
        tool_name: str,
        tool_call_id: str | None,
    ) -> list[dict[str, object]]:
        fence = self._fence or current_run_fence()
        if (
            tool_name == "execute_in_skill"
            and fence
            and fence.contract_version == 1
            and fence.skill_policy_mode == "enforce"
        ):
            return await self._chat_exports(tool_call_id) if tool_call_id else []
        if tool_name == "export_saved_pdf":
            return await self._chat_exports()
        if (
            tool_name not in ARTIFACT_SOURCE_TOOL_NAMES
            and tool_name != self.context.source_tool_name
        ):
            return []

        async with self.session_factory() as db:
            await validated_artifact_conversation(
                db, self.context.conversation_id, self.context.org_context
            )
        after = await snapshot_output_dir(self.context.output_dir, previous=self._snapshot)
        deltas = diff_snapshots(self._snapshot, after)
        if not deltas:
            self._snapshot = after
            return []

        async with self.session_factory() as db:
            events = await ingest_changed_files(
                db,
                context=replace(self.context, source_tool_name=tool_name),
                deltas=deltas,
                storage=self.storage,
                tool_call_id=tool_call_id,
                fence=self._fence,
            )
            await db.commit()
            self._snapshot = after
            return events


async def _validate_target(
    db: AsyncSession, context: ArtifactRuntimeContext, fence: RunFence | None
) -> None:
    fence = fence or current_run_fence()
    if fence is not None:
        run = await lock_run_fence(db, fence)
        if (
            str(run.id) != context.assistant_msg_id
            or run.conversation_id != context.conversation_id
            or run.org_id != context.org_context.org_id
            or run.tenant_id != context.org_context.tenant_id
            or run.user_id != context.org_context.user_id
        ):
            raise conversation_not_found()
    conversation = await validated_artifact_conversation(
        db, context.conversation_id, context.org_context
    )
    if conversation.agent_id != context.agent_id:
        raise conversation_not_found()


async def ingest_changed_files(
    db: AsyncSession,
    *,
    context: ArtifactRuntimeContext,
    deltas: list[ArtifactDelta],
    storage: ArtifactStorageBackend,
    tool_call_id: str | None,
    fence: RunFence | None = None,
    goal_output_receipt: bool = False,
) -> list[dict[str, object]]:
    from app.services.artifact_service import _sha256_file

    await _validate_target(db, context, fence)
    events: list[dict[str, object]] = []
    for delta in deltas:
        state = delta.state
        normalized = state.normalized
        if delta.op == "deleted":
            deleted_artifacts = (
                (
                    await db.execute(
                        select(ConversationArtifact)
                        .where(
                            ConversationArtifact.conversation_id == context.conversation_id,
                            private_scope_predicate(ConversationArtifact, context.org_context),
                            ConversationArtifact.assistant_msg_id == context.assistant_msg_id,
                            ConversationArtifact.logical_path == normalized.logical_path,
                            ConversationArtifact.status != "deleted",
                        )
                        .order_by(ConversationArtifact.updated_at.desc())
                    )
                )
                .scalars()
                .all()
            )
            for artifact in deleted_artifacts:
                artifact.tool_call_id = tool_call_id
                artifact.source_tool_name = context.source_tool_name
                artifact.status = "deleted"
                artifact.branch_checkpoint_id = context.branch_checkpoint_id
                artifact.linked_message_ids = (
                    context.linked_message_ids or artifact.linked_message_ids
                )
                await db.flush()
                summary = await _summary_from_artifact(db, artifact)
                events.append(_file_event_payload("deleted", summary).model_dump(mode="json"))
            continue

        sha256 = state.sha256 or await _sha256_file(state.path)
        existing = (
            await db.execute(
                select(ConversationArtifact).where(
                    and_(
                        private_scope_predicate(ConversationArtifact, context.org_context),
                        ConversationArtifact.conversation_id == context.conversation_id,
                        ConversationArtifact.assistant_msg_id == context.assistant_msg_id,
                        ConversationArtifact.logical_path == normalized.logical_path,
                    )
                )
            )
        ).scalar_one_or_none()

        managed = not goal_output_receipt and await asyncio.to_thread(
            validate_document_output, state, context.assistant_msg_id, sha256
        )
        if managed and existing is not None:
            from app.models.document_generation_output import DocumentGenerationOutput

            receipt = await db.get(DocumentGenerationOutput, existing.id)
            if receipt is None or receipt.checked_sha256 != sha256:
                raise ValueError("Conflicting document publication")
            continue
        studio = managed if isinstance(managed, (sources.Receipt, sources.AuthorReceipt)) else None
        if studio:
            await sources.recheck(db, context.org_context, context.conversation_id, studio)
        if (
            existing is not None
            and goal_output_receipt
            and (existing.status == "deleted" or existing.sha256 != sha256)
        ):
            from app.agent_runtime.skill_sandbox import SkillSandboxError

            raise SkillSandboxError("goal artifact conflicts with an existing version.")
        if (
            existing is not None
            and existing.sha256 == sha256
            and (
                goal_output_receipt
                or (existing.metadata_json or {}).get("goal_output_sha256") == sha256
            )
        ):
            if existing.status == "deleted":
                continue
            if tool_call_id is not None:
                existing.tool_call_id = tool_call_id
            if goal_output_receipt:
                existing.metadata_json = {
                    **(existing.metadata_json or {}),
                    "goal_output_sha256": sha256,
                }
            await db.flush()
            summary = await _summary_from_artifact(db, existing)
            events.append(_file_event_payload("updated", summary).model_dump(mode="json"))
            continue

        op: FileEventOperation = "created" if existing is None else "updated"
        version_number = 1
        if existing is not None:
            version_number = (
                (
                    await db.execute(
                        select(func.max(ArtifactVersion.version_number)).where(
                            ArtifactVersion.artifact_id == existing.id
                        )
                    )
                ).scalar_one()
                or 0
            ) + 1

        artifact = existing or ConversationArtifact(
            id=uuid.uuid4(),
            user_id=context.org_context.user_id,
            org_id=context.org_context.org_id,
            tenant_id=context.org_context.tenant_id,
            agent_id=context.agent_id,
            conversation_id=context.conversation_id,
            assistant_msg_id=context.assistant_msg_id,
            logical_path=normalized.logical_path,
            display_name=normalized.display_name,
            extension=normalized.extension,
            mime_type=normalized.mime_type,
            artifact_kind=normalized.artifact_kind,
            size_bytes=state.size_bytes,
            sha256=sha256,
            status="ready",
            source_tool_name=context.source_tool_name,
            tool_call_id=tool_call_id,
            branch_checkpoint_id=context.branch_checkpoint_id,
            linked_message_ids=context.linked_message_ids,
            metadata_json={"goal_output_sha256": sha256} if goal_output_receipt else {},
        )
        if existing is None:
            db.add(artifact)
            await db.flush()

        version_id = uuid.uuid4()
        stored = await storage.put_file(
            conversation_id=context.conversation_id,
            artifact_id=artifact.id,
            version_number=version_number,
            display_name=normalized.display_name,
            source_path=state.path,
            tenant_id=context.org_context.tenant_id,
            object_version_id=version_id if fence is not None else None,
        )
        if managed and (stored.path is None or await _sha256_file(stored.path) != sha256):
            raise ValueError("Stored document did not pass validation")
        version = ArtifactVersion(
            id=version_id,
            artifact_id=artifact.id,
            version_number=version_number,
            storage_provider=stored.storage_provider,
            bucket=stored.bucket,
            object_key=stored.object_key,
            original_filename=normalized.display_name,
            size_bytes=state.size_bytes,
            sha256=sha256,
            metadata_json={"mime_type": normalized.mime_type},
        )
        db.add(version)

        artifact.tool_call_id = tool_call_id
        artifact.source_tool_name = context.source_tool_name
        artifact.display_name = normalized.display_name
        artifact.extension = normalized.extension
        artifact.mime_type = normalized.mime_type
        artifact.artifact_kind = normalized.artifact_kind
        artifact.size_bytes = state.size_bytes
        artifact.sha256 = sha256
        artifact.status = "ready"
        artifact.current_version_id = version.id
        artifact.branch_checkpoint_id = context.branch_checkpoint_id
        artifact.linked_message_ids = context.linked_message_ids

        await db.flush()
        if managed:
            db.add(
                generation_receipt(
                    artifact.id,
                    version.id,
                    context.conversation_id,
                    context.assistant_msg_id,
                    normalized.logical_path,
                    sha256,
                    studio=studio,
                )
            )
            await db.flush()
        summary = await _summary_from_artifact(db, artifact)
        events.append(_file_event_payload(op, summary).model_dump(mode="json"))

    return events
