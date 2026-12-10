"""Rename an approved Room file by publishing the same inspected bytes under a new version."""

from dataclasses import replace
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.service import AuthzService
from app.conversation_gate.room_files import inspect_room_file
from app.conversation_gate.room_text import read_room_text_policy
from app.schemas.room_files import RenameRoomFile, RoomPublishedFileView
from app.services.room_file_access import access_file_room, file_scope
from app.services.room_file_publications import (
    _changed,
    _FileCommand,
    _next_version,
    _prior,
    _published,
    _store_publication,
    file_content,
    published_version,
)


async def rename_file(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    version_id: UUID,
    body: RenameRoomFile,
    authz: AuthzService | None = None,
) -> tuple[RoomPublishedFileView, bool]:
    command = _FileCommand(
        body.client_request_id,
        {
            "source_version_id": str(version_id),
            "expected_version": body.expected_version,
            "name": body.name,
        },
        expected_version=body.expected_version,
        rename_source_id=version_id,
    )
    period, saved = await _prior(db, actor, room_id, command, authz)
    if saved is not None:
        return await published_version(
            db, actor, room_id=room_id, version_id=saved.id, authz=authz
        ), False
    source, _ = await _published(db, actor, room_id, version_id)
    if source.version != command.expected_version:
        raise _changed()
    command = replace(command, file_id=source.file_id)
    policy = await read_room_text_policy(db, actor.tenant_id)
    await _next_version(db, actor, room_id, command, period, policy)
    original = await file_content(db, actor, room_id=room_id, version_id=version_id, authz=authz)
    _, current_period = await access_file_room(db, actor, room_id, command.permission, authz=authz)
    if current_period != period:
        raise room_not_found()
    policy = await read_room_text_policy(db, actor.tenant_id)
    await db.commit()
    checked = await inspect_room_file(
        policy,
        scope=file_scope(actor, room_id, "rename", command.id),
        filename=body.name,
        media_type=original.media_type,
        content=original.content,
        direction="ingress",
    )
    view, created = await _store_publication(db, actor, room_id, command, checked, period, authz)
    return await published_version(
        db, actor, room_id=room_id, version_id=view.id, authz=authz
    ), created
