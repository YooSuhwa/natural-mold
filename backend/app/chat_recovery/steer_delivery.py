"""Proof for recovering a checkpointed upload before its model call begins."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.attachment_inputs import ATTACHMENT_REFS_KEY
from app.agent_runtime.model_input_receipt import content_digest
from app.chat_recovery.fence import current_run_fence, lock_run_fence, open_run_session
from app.chat_recovery.identity import ATTACHMENT_LOADER

if TYPE_CHECKING:
    from uuid import UUID

    from app.agent_runtime.chat_steer_protocol import StagedSteerExtras
    from app.models.conversation_run_steer import ConversationRunSteer

STAGED_UPLOADS = "recovery_staged_steer_uploads"


def verified_attachment_kwargs(kwargs: object, digest: str | None) -> bool:
    if digest is None:
        return kwargs == {}
    if not isinstance(kwargs, Mapping) or set(kwargs) != {ATTACHMENT_REFS_KEY}:
        return False
    refs = kwargs[ATTACHMENT_REFS_KEY]
    try:
        return isinstance(refs, list) and content_digest(refs) == digest
    except (TypeError, ValueError):
        return False


async def record_recoverable_steer_stage(
    db: AsyncSession,
    run_id: UUID,
    rows: Sequence[ConversationRunSteer],
    extras: Mapping[UUID, StagedSteerExtras],
) -> None:
    fence = current_run_fence()
    if fence is None or fence.run_id != run_id or not any(row.attachment_ids for row in rows):
        return
    proof: dict[str, dict[str, Any]] = {}
    for row in rows:
        extra = extras.get(row.id)
        refs = extra.refs if extra is not None else []
        if (
            row.resource_context is not None
            or (extra is not None and extra.context_text is not None)
            or [ref["id"] for ref in refs] != row.attachment_ids
        ):
            return  # A partial upload or a separate context message has no replay proof.
        proof[str(row.id)] = {
            "uploads": row.attachment_ids,
            "refs": content_digest(refs) if refs else None,
            "dispatch_started": False,
        }

    # stage_extras may have just updated image admission on this same row.
    await db.flush()
    run = await lock_run_fence(db, fence)
    metadata = run.metadata_json or {}
    if metadata.get(ATTACHMENT_LOADER) == 1:
        existing = metadata.get(STAGED_UPLOADS) or {}
        run.metadata_json = {**metadata, STAGED_UPLOADS: {**existing, **proof}}


async def seal_steer_dispatch(run_id: UUID, staged: Collection[str]) -> None:
    """Commit before entering the model wrapper, even if that wrapper later rejects the call."""
    fence = current_run_fence()
    if fence is None or fence.run_id != run_id:
        return
    async with open_run_session(fence) as db:
        run = await lock_run_fence(db, fence)
        metadata = run.metadata_json or {}
        proof = metadata.get(STAGED_UPLOADS) or {}
        changed = {
            key: {**proof[key], "dispatch_started": True}
            for key in staged
            if key in proof and proof[key]["dispatch_started"] is False
        }
        if changed:
            run.metadata_json = {**metadata, STAGED_UPLOADS: {**proof, **changed}}
            await db.commit()
