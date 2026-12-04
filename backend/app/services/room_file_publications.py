"""Publish only the exact inspected copy and check the current recipient on every read."""

from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.room_access import room_not_found
from app.authz.service import AuthzService
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_files import (
    FileOperation,
    InspectedRoomFile,
    inspect_room_file,
    require_checked_file,
)
from app.conversation_gate.room_text import read_room_text_policy, recheck_room_policy
from app.exceptions import AppError, ConflictError
from app.models.room import Room, RoomFileVersion
from app.models.room_file import RoomFileCandidate, RoomFilePublication
from app.models.room_journal import RoomCommandReceipt
from app.schemas.room_files import RoomFileView, RoomPublishedFileView
from app.services.room_audit import record_room_event
from app.services.room_file_access import (
    access_file_room,
    file_revoke_scope,
    file_scope,
    file_view,
    inspect_stored_file,
    retained_file_policy,
)
from app.services.room_file_candidates import candidate_content, list_candidates, private_candidate
from app.services.room_file_objects import object_key, retain_staged_object, stage_file_object
from app.services.room_journal import append_event, claim_command, finish_command, lookup_command


def _changed() -> ConflictError:
    return ConflictError("ROOM_FILE_VERSION_CHANGED", "선택한 파일 버전이 변경되었습니다.")


async def _published(
    db: AsyncSession, actor: OrgContext, room_id: UUID, version_id: UUID
) -> tuple[RoomFileVersion, RoomFilePublication]:
    pair = (
        (
            await db.execute(
                select(RoomFileVersion, RoomFilePublication)
                .join(
                    RoomFilePublication,
                    RoomFilePublication.id == RoomFileVersion.id,
                )
                .where(
                    RoomFileVersion.id == version_id,
                    RoomFileVersion.room_id == room_id,
                    RoomFilePublication.room_id == room_id,
                    RoomFilePublication.tenant_id == actor.tenant_id,
                    RoomFilePublication.org_id == actor.org_id,
                    RoomFileVersion.revoked_at.is_(None),
                )
                .execution_options(populate_existing=True)
            )
        )
        .tuples()
        .one_or_none()
    )
    if pair is None:
        raise room_not_found()
    version, record = pair
    await retained_file_policy(db, actor.tenant_id, record)
    return version, record


async def visible_file_metadata(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    version_id: UUID,
    authz: AuthzService | None = None,
) -> RoomFileView | None:
    try:
        await access_file_room(db, actor, room_id, "can_view", authz=authz)
        version, record = await _published(db, actor, room_id, version_id)
    except AppError as error:
        if error.status in (403, 404):
            return None
        raise
    return file_view(version, record.sha256)


async def list_files(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    authz: AuthzService | None = None,
    assignment_id: UUID | None = None,
) -> list[RoomPublishedFileView]:
    await access_file_room(db, actor, room_id, "can_view", authz=authz)
    policy = await read_room_publication_policy(db, actor.tenant_id)
    query = _visible_versions(actor, room_id, policy)
    if assignment_id is not None:
        query = query.where(RoomFilePublication.source_assignment_id == assignment_id)
    pairs = await db.execute(
        query.order_by(RoomFileVersion.created_at.desc(), RoomFileVersion.id.desc())
    )
    return await _public_views(db, actor, room_id, list(pairs.tuples()), authz)


async def _public_views(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    pairs: list[tuple[RoomFileVersion, RoomFilePublication]],
    authz: AuthzService | None,
) -> list[RoomPublishedFileView]:
    from app.services.room_file_attribution import published_file_views

    visible = await visible_file_ids(
        db, actor, room_id=room_id, version_ids={file.id for file, _ in pairs}, authz=authz
    )
    selected = [(file, publication) for file, publication in pairs if file.id in visible]
    views = await published_file_views(db, actor, room_id=room_id, pairs=selected, authz=authz)
    if not views:
        return []
    # Reconfirm version withdrawal after the recipient-specific author and work checks.
    policy = await read_room_publication_policy(db, actor.tenant_id)
    remaining = set(
        await db.scalars(
            _visible_versions(actor, room_id, policy)
            .with_only_columns(RoomFileVersion.id)
            .where(RoomFileVersion.id.in_([view.id for view in views]))
        )
    )
    return [view for view in views if view.id in remaining]


async def visible_file(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    version_id: UUID,
    authz: AuthzService | None = None,
) -> RoomPublishedFileView | None:
    try:
        await access_file_room(db, actor, room_id, "can_view", authz=authz)
        pair = await _published(db, actor, room_id, version_id)
        result = await _public_views(db, actor, room_id, [pair], authz)
    except AppError as exc:
        if exc.status not in (403, 404):
            raise
        return None
    return result[0] if result else None


async def published_version(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    version_id: UUID,
    authz: AuthzService | None = None,
) -> RoomPublishedFileView:
    item = await visible_file(db, actor, room_id=room_id, version_id=version_id, authz=authz)
    if item is None:
        raise room_not_found()
    return item


def _visible_versions(
    actor: OrgContext, room_id: UUID, policy: GatePolicy
) -> Select[tuple[RoomFileVersion, RoomFilePublication]]:
    return (
        select(RoomFileVersion, RoomFilePublication)
        .join(RoomFilePublication, RoomFilePublication.id == RoomFileVersion.id)
        .where(
            RoomFileVersion.room_id == room_id,
            RoomFilePublication.room_id == room_id,
            RoomFilePublication.tenant_id == actor.tenant_id,
            RoomFilePublication.org_id == actor.org_id,
            RoomFileVersion.revoked_at.is_(None),
            RoomFilePublication.policy_semantics == room_policy_semantic_digest(policy),
            RoomFilePublication.detector_version == policy.detector_version,
        )
    )


async def visible_file_ids(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    version_ids: set[UUID],
    authz: AuthzService | None = None,
) -> set[UUID]:
    if not version_ids:
        return set()
    await access_file_room(db, actor, room_id, "can_view", authz=authz)
    policy = await read_room_publication_policy(db, actor.tenant_id)
    return set(
        await db.scalars(
            _visible_versions(actor, room_id, policy)
            .with_only_columns(RoomFileVersion.id)
            .where(RoomFileVersion.id.in_(version_ids))
        )
    )


async def file_content(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    version_id: UUID,
    authz: AuthzService | None = None,
    reference: bool = False,
) -> InspectedRoomFile:
    _, period = await access_file_room(db, actor, room_id, "can_view", authz=authz)
    ver, pub = await _published(db, actor, room_id, version_id)
    value = await inspect_stored_file(
        db,
        actor,
        room_id=room_id,
        scope=file_scope(actor, room_id, "reference" if reference else "read", version_id),
        row=ver,
        record=pub,
    )
    _, current_period = await access_file_room(db, actor, room_id, "can_view", authz=authz)
    if current_period != period:
        raise room_not_found()
    await _published(db, actor, room_id, version_id)
    policy = await read_room_publication_policy(db, actor.tenant_id)
    require_checked_file(
        value,
        scope=file_scope(actor, room_id, "reference" if reference else "read", version_id),
        policy=policy,
        direction="egress",
    )
    return value


@dataclass(frozen=True)
class _FileCommand:
    id: UUID
    payload: dict[str, object]
    file_id: UUID | None = None
    expected_version: int | None = None
    candidate_id: UUID | None = None
    rename_source_id: UUID | None = None

    @property
    def operation(self) -> str:
        if self.rename_source_id:
            return "room_rename_file"
        return "room_publish_file" if self.candidate_id else "room_register_file"

    @property
    def file_operation(self) -> FileOperation:
        if self.rename_source_id:
            return "rename"
        return "publish" if self.candidate_id else "upload"

    @property
    def audit_action(self) -> str:
        if self.rename_source_id:
            return "room.file_rename"
        return "room.file_publish" if self.candidate_id else "room.file_register"

    @property
    def permission(self) -> str:
        return "can_post" if self.candidate_id else "can_edit_room"


async def _replay(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    receipt: RoomCommandReceipt,
    authz: AuthzService | None,
) -> RoomFileView:
    saved = (receipt.result or {}).get("fileVersionId")
    if not isinstance(saved, str):
        raise room_not_found()
    value = await visible_file_metadata(
        db, actor, room_id=room_id, version_id=UUID(saved), authz=authz
    )
    if value is None:
        raise room_not_found()
    return value


async def _prior(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    cmd: _FileCommand,
    authz: AuthzService | None,
    *,
    received_member_period_id: UUID | None = None,
) -> tuple[UUID, RoomFileView | None]:
    _, period = await access_file_room(db, actor, room_id, cmd.permission, authz=authz)
    if received_member_period_id is not None and received_member_period_id != period:
        raise room_not_found()
    if cmd.candidate_id:
        await private_candidate(
            db, actor, room_id=room_id, version_id=cmd.candidate_id, authz=authz
        )
    old = await lookup_command(
        db,
        actor,
        room_id=room_id,
        command_id=cmd.id,
        operation=cmd.operation,
        payload=cmd.payload,
        member_period_id=period,
    )
    return period, await _replay(db, actor, room_id, old, authz) if old else None


async def _next_version(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    cmd: _FileCommand,
    period: UUID,
    policy: GatePolicy,
) -> int:
    if cmd.file_id is None:
        return 1
    # Compare the version presented to the editor, while reserving every historical number.
    visible = (
        _visible_versions(actor, room_id, policy)
        .with_only_columns(func.max(RoomFileVersion.version))
        .where(RoomFileVersion.file_id == cmd.file_id)
        .correlate(None)
        .scalar_subquery()
    )
    current, highest = (
        await db.execute(
            select(visible, func.max(RoomFileVersion.version)).where(
                RoomFileVersion.room_id == room_id, RoomFileVersion.file_id == cmd.file_id
            )
        )
    ).one()
    if current is None or highest is None:
        raise room_not_found()
    if current == cmd.expected_version:
        return highest + 1
    # A concurrent copy with this exact command may already have advanced the file.
    existing = await lookup_command(
        db,
        actor,
        room_id=room_id,
        command_id=cmd.id,
        operation=cmd.operation,
        payload=cmd.payload,
        member_period_id=period,
    )
    if existing is None:
        raise _changed()
    return highest + 1


@dataclass(frozen=True)
class _PublicationTarget:
    room: Room
    period: UUID
    policy: GatePolicy
    candidate: RoomFileCandidate | None
    version: int
    attribution_id: UUID | None


async def _store_publication(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    cmd: _FileCommand,
    checked: InspectedRoomFile,
    initial_period: UUID,
    authz: AuthzService | None,
) -> tuple[RoomFileView, bool]:
    async def validate() -> _PublicationTarget:
        room = await lock_room_command(db, actor, room_id)
        _, period = await access_file_room(db, actor, room_id, cmd.permission, authz=authz)
        if period != initial_period:
            raise room_not_found()
        policy = await read_room_text_policy(db, actor.tenant_id)
        scope = file_scope(actor, room_id, cmd.file_operation, cmd.candidate_id or cmd.id)
        require_checked_file(
            checked,
            scope=scope,
            policy=policy,
            direction="egress" if cmd.candidate_id else "ingress",
        )
        await recheck_room_policy(db, actor.tenant_id, policy)
        candidate = None
        if cmd.candidate_id:
            candidate = await private_candidate(
                db, actor, room_id=room_id, version_id=cmd.candidate_id, authz=authz
            )
            if (candidate.sha256, candidate.name, candidate.media_type, candidate.byte_size) != (
                checked.sha256,
                checked.filename,
                checked.media_type,
                checked.size,
            ):
                raise _changed()
        attribution_id = None
        if cmd.rename_source_id:
            from app.services.room_file_attribution import attribution_version_id

            source, original = await _published(db, actor, room_id, cmd.rename_source_id)
            if (
                source.file_id,
                source.version,
                source.media_type,
                source.byte_size,
                original.sha256,
            ) != (
                cmd.file_id,
                cmd.expected_version,
                checked.media_type,
                checked.size,
                checked.sha256,
            ):
                raise _changed()
            attribution_id = await attribution_version_id(
                db, actor, version=source, publication=original
            )
        version = await _next_version(db, actor, room_id, cmd, period, policy)
        return _PublicationTarget(room, period, policy, candidate, version, attribution_id)

    await db.commit()
    async with stage_file_object(
        db, actor, room_id=room_id, checked=checked, before_put=validate
    ) as obj:
        target = await validate()
        candidate, policy, version = target.candidate, target.policy, target.version
        await retain_staged_object(db, obj)
        receipt, replayed = await claim_command(
            db,
            actor,
            room_id=room_id,
            command_id=cmd.id,
            operation=cmd.operation,
            payload=cmd.payload,
            member_period_id=target.period,
        )
        if replayed:
            return await _replay(db, actor, room_id, receipt, authz), False
        if candidate:
            prior = await db.scalar(
                select(RoomFilePublication).where(
                    RoomFilePublication.room_id == room_id,
                    RoomFilePublication.source_candidate_id == candidate.id,
                )
            )
            if prior:
                view = await visible_file_metadata(
                    db, actor, room_id=room_id, version_id=prior.id, authz=authz
                )
                if view is None:
                    raise room_not_found()
                await finish_command(
                    db,
                    receipt,
                    {
                        "fileId": str(view.file_id),
                        "fileVersionId": str(view.id),
                        "version": view.version,
                    },
                )
                await db.commit()
                return view, False
        ver = RoomFileVersion(
            id=uuid4(),
            tenant_id=actor.tenant_id,
            org_id=actor.org_id,
            room_id=room_id,
            file_id=cmd.file_id or uuid4(),
            version=version,
            name=checked.filename,
            storage_key=object_key(obj),
            media_type=checked.media_type,
            byte_size=checked.size,
            created_by=actor.user_id,
        )
        db.add(ver)
        await db.flush()
        pub = RoomFilePublication(
            id=ver.id,
            tenant_id=actor.tenant_id,
            org_id=actor.org_id,
            room_id=room_id,
            object_id=obj.id,
            receipt_id=receipt.id,
            approved_by=actor.user_id,
            source_candidate_id=cmd.candidate_id,
            source_assignment_id=candidate.assignment_id if candidate else None,
            sha256=checked.sha256,
            policy_version=checked.policy_version,
            policy_semantics=room_policy_semantic_digest(policy),
            detector_version=checked.detector_version,
        )
        db.add(pub)
        await db.flush()
        await append_event(
            db,
            actor,
            room_id=room_id,
            origin_kind="room_file_version",
            origin_id=ver.id,
            ordinal=0,
            frame=0,
            kind="file.published",
            audience="room",
            policy_version=policy.version,
            object_version=ver.version,
        )
        result: dict[str, object] = {
            "fileId": str(ver.file_id),
            "fileVersionId": str(ver.id),
            "version": ver.version,
        }
        audit: dict[str, object] = {"file_version_id": str(ver.id), "version": ver.version}
        if target.attribution_id is not None:
            result["attributionFileVersionId"] = str(target.attribution_id)
            audit["source_file_version_id"] = str(cmd.rename_source_id)
        await finish_command(db, receipt, result)
        await record_room_event(
            db,
            target.room,
            actor.user_id,
            cmd.audit_action,
            audit,
        )
        view = file_view(ver, pub.sha256)
        await db.commit()
        return view, True


async def register_file(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    command_id: UUID,
    filename: str,
    media_type: str,
    content: bytes,
    file_id: UUID | None = None,
    expected_version: int | None = None,
    received_member_period_id: UUID | None = None,
    authz: AuthzService | None = None,
) -> tuple[RoomPublishedFileView, bool]:
    cmd = _FileCommand(
        command_id,
        {
            "filename": filename,
            "media_type": media_type,
            "sha256": sha256(content).hexdigest(),
            "file_id": str(file_id) if file_id else None,
            "expected_version": expected_version,
        },
        file_id=file_id,
        expected_version=expected_version,
    )
    period, prior = await _prior(
        db, actor, room_id, cmd, authz, received_member_period_id=received_member_period_id
    )
    if prior is not None:
        return await published_version(
            db, actor, room_id=room_id, version_id=prior.id, authz=authz
        ), False
    policy = await read_room_text_policy(db, actor.tenant_id)
    await db.commit()
    checked = await inspect_room_file(
        policy,
        scope=file_scope(actor, room_id, "upload", command_id),
        filename=filename,
        media_type=media_type,
        content=content,
        direction="ingress",
    )
    saved, created = await _store_publication(db, actor, room_id, cmd, checked, period, authz)
    return await published_version(
        db, actor, room_id=room_id, version_id=saved.id, authz=authz
    ), created


async def publish_candidate(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    candidate_id: UUID,
    command_id: UUID,
    expected_sha256: str,
    authz: AuthzService | None = None,
) -> tuple[RoomPublishedFileView, bool]:
    cmd = _FileCommand(
        command_id,
        {"candidate_id": str(candidate_id), "sha256": expected_sha256},
        candidate_id=candidate_id,
    )
    period, prior = await _prior(db, actor, room_id, cmd, authz)
    if prior is not None:
        return await published_version(
            db, actor, room_id=room_id, version_id=prior.id, authz=authz
        ), False
    await read_room_text_policy(db, actor.tenant_id)
    checked = await candidate_content(
        db, actor, room_id=room_id, version_id=candidate_id, publishing=True, authz=authz
    )
    if checked.sha256 != expected_sha256:
        raise _changed()
    saved, created = await _store_publication(db, actor, room_id, cmd, checked, period, authz)
    return await published_version(
        db, actor, room_id=room_id, version_id=saved.id, authz=authz
    ), created


async def revoke_file(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    version_id: UUID,
    command_id: UUID,
    authz: AuthzService | None = None,
) -> None:
    from datetime import UTC, datetime

    room = await lock_room_command(db, actor, room_id)
    capability, period = await file_revoke_scope(db, actor, room_id, authz=authz)
    pair = (
        (
            await db.execute(
                select(RoomFileVersion, RoomFilePublication)
                .join(RoomFilePublication, RoomFilePublication.id == RoomFileVersion.id)
                .where(
                    RoomFileVersion.id == version_id,
                    RoomFileVersion.room_id == room_id,
                    RoomFilePublication.room_id == room_id,
                    RoomFilePublication.org_id == actor.org_id,
                    RoomFilePublication.tenant_id == actor.tenant_id,
                )
            )
        )
        .tuples()
        .one_or_none()
    )
    if pair is None or not capability.allows(pair[1].approved_by):
        raise room_not_found()
    version, record = pair
    receipt, old = await claim_command(
        db,
        actor,
        room_id=room_id,
        command_id=command_id,
        operation="room_revoke_file",
        payload={"version_id": str(version_id)},
        member_period_id=period,
    )
    if old:
        return
    if version.revoked_at is not None:
        raise room_not_found()
    version.revoked_at = datetime.now(UTC)
    await append_event(
        db,
        actor,
        room_id=room_id,
        origin_kind="room_file_version",
        origin_id=version.id,
        ordinal=1,
        frame=0,
        kind="file.revoked",
        audience="room",
        policy_version=record.policy_version,
        object_version=version.version + 1,
    )
    await finish_command(
        db,
        receipt,
        {
            "fileId": str(version.file_id),
            "fileVersionId": str(version.id),
            "version": version.version,
        },
    )
    await record_room_event(
        db, room, actor.user_id, "room.file_revoke", {"file_version_id": str(version.id)}
    )
    await db.commit()


async def can_publish_assignment_file(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    assignment_id: UUID,
    authz: AuthzService | None = None,
) -> bool:
    return bool(
        await publishable_file_ids(
            db, actor, room_id=room_id, assignment_id=assignment_id, authz=authz
        )
    )


async def publishable_file_ids(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    assignment_id: UUID,
    authz: AuthzService | None = None,
    exact_attempt: bool = False,
) -> list[UUID]:
    try:
        await access_file_room(db, actor, room_id, "can_post", authz=authz)
        candidates = await list_candidates(
            db,
            actor,
            room_id=room_id,
            assignment_id=assignment_id,
            authz=authz,
            exact_attempt=exact_attempt,
        )
        if not candidates:
            return []
        ids = {item.id for item in candidates}
        published = await db.scalars(
            select(RoomFilePublication.source_candidate_id).where(
                RoomFilePublication.room_id == room_id,
                RoomFilePublication.tenant_id == actor.tenant_id,
                RoomFilePublication.source_candidate_id.in_(ids),
            )
        )
        published_ids = set(published)
        return [candidate.id for candidate in candidates if candidate.id not in published_ids]
    except AppError as error:
        if error.status in (403, 404):
            return []
        raise
