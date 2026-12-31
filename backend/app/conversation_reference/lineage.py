"""Freeze private reference scope and record only the sources actually returned."""

from dataclasses import replace
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.chat_recovery.fence import current_run_fence, lock_run_fence
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_reference.queries import (
    ReferenceScope,
    ReferenceUnavailable,
    _files,
    _in_reach,
    _require_on,
)
from app.models.conversation import Conversation
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.services.execution_contract.identity import digest

KEY = "team_sources_v1"


async def matches_object(tenant: UUID, key: str, expected: str) -> bool:
    """A storage that does not answer now raises: the file may still be the same."""
    from starlette.concurrency import run_in_threadpool

    from app.services.artifact_storage import (
        ArtifactStorageBackendUnavailableError,
        get_artifact_storage_backend,
    )
    from app.services.chat_resource_context_sources import _sha256_path

    try:
        storage = get_artifact_storage_backend()
        path = await storage.local_path(object_key=key, tenant_id=tenant)
        return await run_in_threadpool(_sha256_path, path) == expected
    except (FileNotFoundError, ValueError):
        return False
    except (OSError, ArtifactStorageBackendUnavailableError) as exc:
        raise GateRejected(GateReason.STALE_POLICY) from exc


async def capture(
    db: AsyncSession, scope: ReferenceScope, *, verify: frozenset[str] = frozenset()
) -> ReferenceScope:
    chats = await db.execute(
        select(
            Conversation.id,
            Conversation.active_branch_checkpoint_id,
            Conversation.updated_at,
            Conversation.title,
        )
        .where(*_in_reach(scope), Conversation.memory_external_content_at.is_(None))
        .order_by(Conversation.id)
    )
    stamps = {
        str(cid): digest([branch, str(updated), title]) for cid, branch, updated, title in chats
    }
    before = dict(scope.stamps)
    if scope.pinned_chats is not None:
        stamps = {k: v for k, v in stamps.items() if before.get("chat/" + k) == v}
    bound = replace(scope, pinned_chats=tuple(UUID(k) for k in stamps))
    file = ConversationArtifact
    version = aliased(ArtifactVersion)
    files = await db.execute(
        select(
            file.id,
            file.conversation_id,
            file.current_version_id,
            version.sha256,
            file.display_name,
            file.logical_path,
            version.original_filename,
            version.object_key,
        )
        .where(
            *_files(bound),
            version.artifact_id == file.id,
            version.id == file.current_version_id,
            version.sha256 == file.sha256,
        )
        .order_by(file.id)
    )
    approved = {"chat/" + k: v for k, v in stamps.items()}
    ids = []
    for fid, cid, vid, sha, name, path, original, obj in files:
        key = "file/" + str(fid)
        if key in verify and not await matches_object(scope.context.tenant_id, obj, sha):
            continue
        proof = digest([str(cid), stamps[str(cid)], str(vid), sha, name, path, original, obj])
        if scope.pinned_files is None or before.get(key) == proof:
            approved[key] = proof
            ids.append(fid)
    return replace(bound, pinned_files=tuple(ids), stamps=tuple(approved.items()))


async def current(db: AsyncSession, scope: ReferenceScope) -> ReferenceScope:
    return await capture(db, scope) if scope.pinned_chats is not None else scope


async def record(db: AsyncSession, scope: ReferenceScope, keys: list[str]) -> None:
    if scope.run_id is None or not keys:
        return
    fence = current_run_fence()
    if (
        not fence
        or fence.run_id != scope.run_id
        or fence.tenant != scope.context
        or fence.conversation_id != scope.conversation_id
    ):
        raise ReferenceUnavailable
    run = await lock_run_fence(db, fence)
    if run.agent_id != scope.agent_id or run.cancel_requested_at:
        raise ReferenceUnavailable
    await _require_on(db, scope)
    allowed = dict((await capture(db, scope, verify=frozenset(keys))).stamps)
    meta = run.metadata_json or {}
    sources = dict(meta.get(KEY, {}))
    for key in keys:
        if key not in allowed or sources.get(key, allowed[key]) != allowed[key]:
            raise ReferenceUnavailable
        sources[key] = allowed[key]
    run.metadata_json = {**meta, KEY: sources}
    conv = await db.get_one(Conversation, scope.conversation_id)
    from app.team.access import clock

    conv.memory_external_content_at = conv.memory_external_content_at or await clock(db)
    await db.commit()


async def recheck(db: AsyncSession, scope: ReferenceScope, sources: object) -> bool:
    if not isinstance(sources, dict) or not sources:
        return False
    try:
        await _require_on(db, scope)
        live = dict((await capture(db, scope, verify=frozenset(sources))).stamps)
    except ReferenceUnavailable:
        return False
    return all(isinstance(value, str) and live.get(key) == value for key, value in sources.items())
