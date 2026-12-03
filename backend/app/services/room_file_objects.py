"""Private object staging with a durable deletion lease and no public storage URL."""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID

from sqlalchemy import and_, delete, inspect, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import Exists

from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.conversation_gate.room_files import MAX_ROOM_FILE_BYTES, InspectedRoomFile
from app.exceptions import AppError
from app.models.room_file import RoomFileCandidate, RoomFileObject, RoomFilePublication
from app.models.room_result import RoomAssignmentResult
from app.storage.object_store import (
    ObjectNotFoundError,
    ObjectStoreError,
    delete_room_file_object,
    get_object_store,
)
from app.storage.paths import room_file_object_key

logger = logging.getLogger(__name__)


def object_key(item: RoomFileObject) -> str:
    return room_file_object_key(item.tenant_id, item.room_id, item.id)


def _unavailable() -> AppError:
    return AppError("ROOM_FILE_STORAGE_UNAVAILABLE", "파일 저장소에 연결할 수 없습니다.", 503)


async def checked_object_bytes(
    item: RoomFileObject, *, expected_size: int, expected_sha256: str
) -> bytes:
    if not 0 <= expected_size <= MAX_ROOM_FILE_BYTES:
        raise room_not_found()
    buf = bytearray()
    try:
        async for chunk in get_object_store().iter_chunks(object_key(item), 32_768):
            if len(buf) + len(chunk) > expected_size:
                raise room_not_found()
            buf.extend(chunk)
    except ObjectNotFoundError as error:
        raise room_not_found() from error
    except (ObjectStoreError, OSError) as error:
        raise _unavailable() from error
    if len(buf) != expected_size or sha256(buf).hexdigest() != expected_sha256:
        raise room_not_found()
    return bytes(buf)


def _unlinked() -> tuple:
    return (
        ~select(RoomFileCandidate.id)
        .where(RoomFileCandidate.object_id == RoomFileObject.id)
        .exists(),
        ~select(RoomFilePublication.id)
        .where(RoomFilePublication.object_id == RoomFileObject.id)
        .exists(),
    )


async def _lock_lease(db: AsyncSession, tenant_id: UUID, item_id: UUID) -> RoomFileObject | None:
    return await db.scalar(
        select(RoomFileObject)
        .where(RoomFileObject.id == item_id, RoomFileObject.tenant_id == tenant_id)
        .with_for_update()
    )


async def retain_staged_object(db: AsyncSession, item: RoomFileObject) -> None:
    if await _lock_lease(db, item.tenant_id, item.id) is None:
        raise room_not_found()


async def _discard_unlinked(db: AsyncSession, tenant_id: UUID, item_id: UUID) -> bool:
    row = await _lock_lease(db, tenant_id, item_id)
    # Use a fresh statement after waiting on an in-flight writer's row lock.
    unlinked = row is not None and await db.scalar(
        select(RoomFileObject.id).where(RoomFileObject.id == item_id, *_unlinked())
    )
    if row is None or not unlinked:
        await db.commit()
        return False
    await delete_room_file_object(
        get_object_store(), tenant_id=tenant_id, room_id=row.room_id, object_id=row.id
    )
    await db.delete(row)
    await db.commit()
    return True


async def _put_checked(key: str, checked: InspectedRoomFile) -> None:
    # Both local and S3 adapters can complete native I/O after cancellation.
    # Keep the lease locked until the writer can no longer recreate the object.
    write = asyncio.create_task(
        get_object_store().put_bytes(key, checked.content, content_type=checked.media_type)
    )
    try:
        await asyncio.shield(write)
    except asyncio.CancelledError:
        while not write.done():
            try:
                await asyncio.shield(write)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not write.cancelled():
            write.exception()
        raise


@asynccontextmanager
async def stage_file_object(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    checked: InspectedRoomFile,
    before_put: Callable[[], Awaitable[object]],
) -> AsyncIterator[RoomFileObject]:
    """The caller owns this session and commits a reference before returning from the block."""
    item = RoomFileObject(
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        room_id=room_id,
        cleanup_after=datetime.now(UTC) + timedelta(hours=1),
    )
    db.add(item)
    await db.flush()
    item_id, key = item.id, object_key(item)
    await db.commit()
    interrupted = False
    try:
        await before_put()
        # This is a private write permit. Release the tenant and Room command locks
        # before external storage; the caller reacquires them to commit a publication.
        await db.commit()
        await retain_staged_object(db, item)
        await _put_checked(key, checked)
        await db.commit()
        await checked_object_bytes(item, expected_size=checked.size, expected_sha256=checked.sha256)
        yield item
    except asyncio.CancelledError:
        interrupted = True
        raise
    except (ObjectStoreError, OSError) as error:
        raise _unavailable() from error
    finally:
        # Requery durable ownership even when commit acknowledgement was lost.
        # Cancellation or an unavailable store leaves the lease to the retention sweep.
        await db.rollback()
        if not interrupted:
            try:
                await _discard_unlinked(db, actor.tenant_id, item_id)
            except (ObjectStoreError, OSError):
                await db.rollback()
                logger.warning("Room file cleanup deferred after an object storage failure")


def candidate_result_exists() -> Exists:
    return (
        select(RoomAssignmentResult.id)
        .where(
            RoomAssignmentResult.id == RoomFileCandidate.result_id,
            RoomAssignmentResult.room_id == RoomFileCandidate.room_id,
            RoomAssignmentResult.tenant_id == RoomFileCandidate.tenant_id,
            RoomAssignmentResult.org_id == RoomFileCandidate.org_id,
            RoomAssignmentResult.request_id == RoomFileCandidate.request_id,
            RoomAssignmentResult.assignment_id == RoomFileCandidate.assignment_id,
            RoomAssignmentResult.run_id == RoomFileCandidate.run_id,
            RoomAssignmentResult.conversation_id == RoomFileCandidate.conversation_id,
        )
        .exists()
    )


async def _has_result_table(db: AsyncSession) -> bool:
    # i74 file leases predate i76 result records. Missing DDL is not evidence of deletion.
    connection = await db.connection()
    return await connection.run_sync(
        lambda conn: inspect(conn).has_table(RoomAssignmentResult.__tablename__)
    )


async def pending_object_tenants(db: AsyncSession) -> list[UUID]:
    """Find companies with abandoned object leases or removed private result sources."""
    unlinked = select(RoomFileObject.tenant_id).where(
        RoomFileObject.cleanup_after <= datetime.now(UTC), *_unlinked()
    )
    if await _has_result_table(db):
        missing_sources = select(RoomFileCandidate.tenant_id).where(
            RoomFileCandidate.result_id.is_not(None), ~candidate_result_exists()
        )
        return list(await db.scalars(unlinked.union(missing_sources).order_by("tenant_id")))
    return list(await db.scalars(unlinked.distinct().order_by(RoomFileObject.tenant_id)))


async def _release_missing_sources(db: AsyncSession, tenant_id: UUID, limit: int) -> None:
    if not await _has_result_table(db):
        return
    stale = and_(
        RoomFileCandidate.tenant_id == tenant_id,
        RoomFileCandidate.result_id.is_not(None),
        ~candidate_result_exists(),
    )
    candidates = (
        select(RoomFileCandidate.id)
        .where(stale)
        .order_by(RoomFileCandidate.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    released = list(
        await db.scalars(
            delete(RoomFileCandidate)
            .where(RoomFileCandidate.tenant_id == tenant_id, RoomFileCandidate.id.in_(candidates))
            .returning(RoomFileCandidate.object_id)
            .execution_options(synchronize_session=False)
        )
    )
    if released:
        await db.execute(
            update(RoomFileObject)
            .where(RoomFileObject.tenant_id == tenant_id, RoomFileObject.id.in_(released))
            .values(cleanup_after=datetime.now(UTC))
        )
    await db.commit()


async def sweep_unlinked_files(db: AsyncSession, *, tenant_id: UUID, limit: int = 100) -> int:
    await _release_missing_sources(db, tenant_id, limit)
    rows = list(
        await db.scalars(
            select(RoomFileObject.id)
            .where(
                RoomFileObject.tenant_id == tenant_id,
                RoomFileObject.cleanup_after <= datetime.now(UTC),
                *_unlinked(),
            )
            .order_by(RoomFileObject.cleanup_after, RoomFileObject.id)
            .limit(limit)
        )
    )
    deleted = 0
    for item_id in rows:
        try:
            deleted += int(await _discard_unlinked(db, tenant_id, item_id))
        except (ObjectStoreError, OSError):
            await db.rollback()
            # Retry after older pending objects, including those beyond this batch.
            await db.execute(
                update(RoomFileObject)
                .where(
                    RoomFileObject.tenant_id == tenant_id,
                    RoomFileObject.id == item_id,
                    *_unlinked(),
                )
                .values(cleanup_after=datetime.now(UTC))
            )
            await db.commit()
            logger.warning("Room file cleanup deferred after an object storage failure")
    return deleted
