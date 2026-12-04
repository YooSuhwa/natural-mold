"""Immutable private result versions retain the original requester and membership period."""

from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.room_access import room_not_found
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import recheck_room_execution
from app.authz.room_work_audience import RoomRunDetailAudience, require_room_work_audience
from app.authz.service import AuthzService
from app.chat_recovery.fence import current_run_fence, lock_run_fence
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_files import InspectedRoomFile, require_checked_file
from app.conversation_gate.room_text import read_room_text_policy, recheck_room_policy
from app.exceptions import AppError, ConflictError
from app.models.room_file import RoomFileCandidate
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment, RoomRequest
from app.schemas.room_files import RoomFileView
from app.services.room_file_access import (
    access_file_room,
    file_scope,
    file_view,
    inspect_stored_file,
    retained_file_policy,
)
from app.services.room_file_objects import (
    candidate_result_exists,
    retain_staged_object,
    stage_file_object,
)
from app.services.room_timeline_work_scope import timeline_work_source


async def private_candidate(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    version_id: UUID,
    authz: AuthzService | None = None,
) -> RoomFileCandidate:
    row = await db.scalar(
        select(RoomFileCandidate)
        .where(
            RoomFileCandidate.id == version_id,
            RoomFileCandidate.room_id == room_id,
            RoomFileCandidate.tenant_id == actor.tenant_id,
            RoomFileCandidate.org_id == actor.org_id,
            RoomFileCandidate.requester_id == actor.user_id,
            or_(
                RoomFileCandidate.result_id.is_(None),
                candidate_result_exists(),
            ),
        )
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise room_not_found()
    grant = await require_room_work_audience(
        db,
        actor,
        room_id,
        RoomRunDetailAudience(
            row.request_id,
            row.assignment_id,
            row.run_id,
        ),
        authz=authz,
    )
    if row.member_period_id != grant.member_period_id:
        raise room_not_found()
    from app.services.room_file_materials import authorize_assignment_materials

    if row.result_id is not None:
        source = await timeline_work_source(
            db, actor, room_id, row.assignment_id, authz or current_authz()
        )
        assignment = source.attempt
    else:
        assignment = await db.get_one(RoomAssignment, row.assignment_id, populate_existing=True)
    await authorize_assignment_materials(db, actor, assignment=assignment, authz=authz)
    await retained_file_policy(db, actor.tenant_id, row)
    return row


async def list_candidates(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    assignment_id: UUID,
    authz: AuthzService | None = None,
    exact_attempt: bool = False,
) -> list[RoomFileView]:
    _, period = await access_file_room(db, actor, room_id, "can_view", authz=authz)
    assignment = await db.scalar(
        select(RoomAssignment)
        .join(RoomRequest, RoomRequest.id == RoomAssignment.request_id)
        .where(
            RoomAssignment.room_id == room_id,
            RoomAssignment.id == assignment_id,
            RoomAssignment.tenant_id == actor.tenant_id,
            RoomAssignment.org_id == actor.org_id,
            RoomRequest.requester_user_id == actor.user_id,
            RoomRequest.member_period_id == period,
        )
    )
    if assignment is None:
        raise room_not_found()
    query = select(RoomFileCandidate.id).where(
        RoomFileCandidate.room_id == room_id,
        RoomFileCandidate.task_id == assignment.task_id,
        RoomFileCandidate.requester_id == actor.user_id,
        RoomFileCandidate.member_period_id == period,
    )
    if exact_attempt:
        query = query.where(RoomFileCandidate.assignment_id == assignment.id)
    ids = await db.scalars(
        query.order_by(RoomFileCandidate.created_at.desc(), RoomFileCandidate.id.desc())
    )
    visible = []
    for version_id in ids:
        try:
            item = await private_candidate(
                db, actor, room_id=room_id, version_id=version_id, authz=authz
            )
        except AppError as error:
            if error.status in (403, 404):
                continue
            raise
        visible.append(file_view(item, item.sha256))
    return visible


async def candidate_content(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    version_id: UUID,
    publishing: bool = False,
    authz: AuthzService | None = None,
) -> InspectedRoomFile:
    row = await private_candidate(db, actor, room_id=room_id, version_id=version_id, authz=authz)
    scope = file_scope(actor, room_id, "publish" if publishing else "read", row.id)
    checked = await inspect_stored_file(
        db,
        actor,
        room_id=room_id,
        scope=scope,
        row=row,
        record=row,
    )
    refreshed = await private_candidate(
        db, actor, room_id=room_id, version_id=version_id, authz=authz
    )
    policy = await retained_file_policy(db, actor.tenant_id, refreshed)
    require_checked_file(checked, scope=scope, policy=policy, direction="egress")
    return checked


async def _writer_scope(
    db: AsyncSession,
    actor: OrgContext,
    *,
    assignment_id: UUID,
    run_id: UUID,
    result: RoomAssignmentResult | None,
) -> tuple[RoomAssignment, UUID]:
    assignment = await db.get(RoomAssignment, assignment_id, populate_existing=True)
    if assignment is None or (assignment.org_id, assignment.tenant_id) != (
        actor.org_id,
        actor.tenant_id,
    ):
        raise room_not_found()
    if isinstance(actor, RoomExecutionContext):
        await recheck_room_execution(db, actor, before_tool=True)
        fence = current_run_fence()
        if fence is None or (fence.run_id, fence.conversation_id) != (
            run_id,
            actor.conversation_id,
        ):
            raise room_not_found()
        await lock_run_fence(db, fence)
        return assignment, actor.member_period_id
    if (
        result is None
        or result.room_id != assignment.room_id
        or result.request_id != assignment.request_id
        or result.assignment_id != assignment.id
        or result.run_id != run_id
    ):
        raise room_not_found()
    from app.services.room_result_projection import authorize_result_preview

    _, _, request, _ = await authorize_result_preview(
        db, actor, assignment.room_id, assignment.id, result.id
    )
    return assignment, request.member_period_id


async def _save_candidate(
    db: AsyncSession,
    actor: OrgContext,
    *,
    assignment_id: UUID,
    run_id: UUID,
    conversation_id: UUID,
    checked: InspectedRoomFile,
    expected_sha256: str | None,
    result: RoomAssignmentResult | None,
) -> RoomFileCandidate:
    from app.services.room_file_materials import (
        authorize_assignment_materials,
        result_file_format_for_row,
    )

    async def validate() -> tuple[RoomAssignment, UUID, str]:
        assignment, period = await _writer_scope(
            db, actor, assignment_id=assignment_id, run_id=run_id, result=result
        )
        await authorize_assignment_materials(db, actor, assignment=assignment)
        fmt = await result_file_format_for_row(db, assignment=assignment)
        if fmt is None or checked.media_type != (
            "text/plain" if fmt == "text" else "text/markdown"
        ):
            raise room_not_found()
        if result is not None and (
            checked.content != result.body.encode("utf-8")
            or checked.filename != ("result.txt" if fmt == "text" else "result.md")
        ):
            raise room_not_found()
        policy = await read_room_text_policy(db, actor.tenant_id)
        require_checked_file(
            checked,
            scope=file_scope(actor, assignment.room_id, "generate", assignment.id),
            policy=policy,
            direction="egress",
        )
        return assignment, period, room_policy_semantic_digest(policy)

    work, _, _ = await validate()
    room_id = work.room_id
    await db.commit()

    async def validate_locked() -> tuple[RoomAssignment, UUID, str]:
        await lock_room_command(db, actor, room_id)
        work, period, semantics = await validate()
        policy = await read_room_text_policy(db, actor.tenant_id)
        await recheck_room_policy(db, actor.tenant_id, policy)
        return work, period, semantics

    async with stage_file_object(
        db, actor, room_id=room_id, checked=checked, before_put=validate_locked
    ) as obj:
        work, period, semantics = await validate_locked()
        await retain_staged_object(db, obj)
        if result is not None:
            old = await db.scalar(
                select(RoomFileCandidate).where(RoomFileCandidate.result_id == result.id)
            )
            if old:
                await db.commit()
                return old
        latest = await db.scalar(
            select(RoomFileCandidate)
            .where(
                RoomFileCandidate.room_id == room_id,
                RoomFileCandidate.task_id == work.task_id,
                RoomFileCandidate.requester_id == actor.user_id,
                RoomFileCandidate.member_period_id == period,
                RoomFileCandidate.name == checked.filename,
            )
            .order_by(RoomFileCandidate.version.desc())
            .limit(1)
        )
        if expected_sha256 is not None and (latest is None or latest.sha256 != expected_sha256):
            raise ConflictError("ROOM_FILE_VERSION_CHANGED", "파일 버전이 변경되었습니다.")
        if (
            result is None
            and latest
            and latest.run_id == run_id
            and latest.sha256 == checked.sha256
        ):
            await db.commit()
            return latest
        item = RoomFileCandidate(
            room_id=room_id,
            tenant_id=actor.tenant_id,
            org_id=actor.org_id,
            file_id=latest.file_id if latest else uuid4(),
            version=latest.version + 1 if latest else 1,
            assignment_id=work.id,
            task_id=work.task_id,
            request_id=work.request_id,
            run_id=run_id,
            conversation_id=conversation_id,
            requester_id=actor.user_id,
            member_period_id=period,
            object_id=obj.id,
            result_id=result.id if result else None,
            name=checked.filename,
            media_type=checked.media_type,
            byte_size=checked.size,
            sha256=checked.sha256,
            policy_version=checked.policy_version,
            detector_version=checked.detector_version,
            policy_semantics=semantics,
        )
        db.add(item)
        await db.commit()
        return item


async def record_generated_file(
    db: AsyncSession,
    context: RoomExecutionContext,
    *,
    checked: InspectedRoomFile,
    expected_sha256: str | None = None,
) -> RoomFileCandidate:
    fence = current_run_fence()
    if fence is None or fence.conversation_id != context.conversation_id:
        raise room_not_found()
    return await _save_candidate(
        db,
        context,
        assignment_id=context.assignment_id,
        run_id=fence.run_id,
        conversation_id=context.conversation_id,
        checked=checked,
        expected_sha256=expected_sha256,
        result=None,
    )


async def read_generated_file(
    db: AsyncSession, context: RoomExecutionContext, *, safe_filename: str
) -> bytes | None:
    await recheck_room_execution(db, context, before_tool=True)
    row = await db.scalar(
        select(RoomFileCandidate)
        .where(
            RoomFileCandidate.room_id == context.room_id,
            RoomFileCandidate.task_id == context.task_id,
            RoomFileCandidate.requester_id == context.user_id,
            RoomFileCandidate.member_period_id == context.member_period_id,
            RoomFileCandidate.name == safe_filename,
        )
        .order_by(RoomFileCandidate.version.desc())
        .limit(1)
    )
    if not row:
        return None
    checked = await candidate_content(db, context, room_id=context.room_id, version_id=row.id)
    return checked.content


async def record_result_candidate(
    db: AsyncSession, actor: OrgContext, *, result_id: UUID, checked: InspectedRoomFile
) -> RoomFileCandidate:
    result = await db.get(RoomAssignmentResult, result_id, populate_existing=True)
    if result is None or (result.tenant_id, result.org_id) != (actor.tenant_id, actor.org_id):
        raise room_not_found()
    if checked.content != result.body.encode("utf-8"):
        raise room_not_found()
    return await _save_candidate(
        db,
        actor,
        assignment_id=result.assignment_id,
        run_id=result.run_id,
        conversation_id=result.conversation_id,
        checked=checked,
        expected_sha256=None,
        result=result,
    )
