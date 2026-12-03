"""Exercise Room file cleanup through the scheduler, purge receipts and company archive."""

import json
import zipfile
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import scheduler, scheduler_runtime
from app.config import settings
from app.database import SCOPE_INFO_KEY
from app.models.agent import Agent
from app.models.message_event import MessageEvent
from app.models.organization import Tenant
from app.models.room import RoomFileVersion
from app.models.room_file import RoomFileCandidate, RoomFileObject, RoomFilePublication
from app.models.room_journal import RoomCommandReceipt
from app.models.room_result import RoomAssignmentResult
from app.models.tenant_purge import TenantPurge
from app.scheduler_job_ids import LeaderSchedulerJobId
from app.services import room_file_objects
from app.services.platform.tenant_export_archive import write_archive
from app.services.platform.tenant_purge_job import run_tenant_purge_job
from app.storage import object_store
from app.storage.object_store import LocalObjectStore, ObjectStoreError
from app.storage.paths import room_file_object_key
from tests.authz.i07_company_seed import SeededCompany, seed_company
from tests.conftest import TestSession
from tests.integration.room_work_graph import insert_work_graph


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LocalObjectStore:
    # An object-store root may deliberately overlap a scanned company data folder.
    root = tmp_path / "data"
    store = LocalObjectStore(root)
    monkeypatch.setattr(settings, "data_root", str(root))
    monkeypatch.setattr(settings, "storage_local_root", str(root))
    monkeypatch.setattr(object_store, "_STORE", store)
    return store


async def _graph(db: AsyncSession, company: SeededCompany) -> dict[str, UUID]:
    agent = await db.scalar(select(Agent.id).where(Agent.user_id == company.owner_ids[0]).limit(1))
    assert agent is not None
    return await (await db.connection()).run_sync(
        insert_work_graph,
        company.tenant_id,
        same_actor={
            "tenants": company.tenant_id,
            "organizations": company.org_id,
            "users": company.owner_ids[0],
            "agents": agent,
        },
    )


async def _lease(
    db: AsyncSession,
    store: LocalObjectStore,
    company: SeededCompany,
    room: UUID,
    *,
    expires_in: int = -1,
    data: bytes = b"staged",
) -> RoomFileObject:
    lease = RoomFileObject(
        id=uuid4(),
        tenant_id=company.tenant_id,
        org_id=company.org_id,
        room_id=room,
        cleanup_after=datetime.now(UTC) + timedelta(hours=expires_in),
    )
    db.add(lease)
    await db.flush()
    await store.put_bytes(room_file_objects.object_key(lease), data)
    return lease


async def _pinned(
    db: AsyncSession, store: LocalObjectStore, company: SeededCompany, graph: dict[str, UUID]
) -> tuple[RoomFileObject, RoomFileObject]:
    scope = {"room_id": graph["rooms"], "tenant_id": company.tenant_id, "org_id": company.org_id}
    data = b"private-source-data-for-s17"
    candidate_object = await _lease(db, store, company, graph["rooms"], data=data)
    publication_object = await _lease(db, store, company, graph["rooms"], data=data)
    proof = {
        "sha256": sha256(data).hexdigest(),
        "detector_version": "test",
        "policy_version": "test",
        "policy_semantics": "test",
    }
    file_id, candidate_id, version_id, receipt_id = (uuid4() for _ in range(4))
    trace = MessageEvent(
        conversation_id=graph["conversations"],
        assistant_msg_id=str(graph["conversation_runs"]),
        events=[],
        status="completed",
    )
    db.add(trace)
    await db.flush()
    source = RoomAssignmentResult(
        **scope,
        assignment_id=graph["room_assignments"],
        request_id=graph["room_requests"],
        run_id=graph["conversation_runs"],
        conversation_id=graph["conversations"],
        trace_id=trace.id,
        ordinal=1,
        frame=0,
        body=data.decode(),
        source_policy_version="source",
        policy_version="test",
        policy_semantic_digest="d" * 64,
        detector_version="test",
    )
    db.add(source)
    await db.flush()
    db.add(
        RoomFileCandidate(
            **scope,
            **proof,
            id=candidate_id,
            result_id=source.id,
            file_id=file_id,
            version=1,
            assignment_id=graph["room_assignments"],
            request_id=graph["room_requests"],
            task_id=graph["room_tasks"],
            run_id=graph["conversation_runs"],
            conversation_id=graph["conversations"],
            requester_id=graph["users"],
            member_period_id=graph["room_member_periods"],
            object_id=candidate_object.id,
            name="private-file-name.txt",
            media_type="text/plain",
            byte_size=len(data),
        )
    )
    db.add(
        RoomCommandReceipt(
            **scope,
            id=receipt_id,
            actor_user_id=graph["users"],
            command_id=uuid4(),
            operation="room_publish_file",
            digest_version="tenant-hmac-v1:test",
            request_digest="c" * 64,
        )
    )
    db.add(
        RoomFileVersion(
            **scope,
            id=version_id,
            file_id=uuid4(),
            version=1,
            name="published-file-name.txt",
            storage_key=room_file_objects.object_key(publication_object),
            media_type="text/plain",
            byte_size=len(data),
            created_by=graph["users"],
        )
    )
    await db.flush()
    db.add(
        RoomFilePublication(
            **scope,
            **proof,
            id=version_id,
            object_id=publication_object.id,
            receipt_id=receipt_id,
            approved_by=graph["users"],
            source_candidate_id=candidate_id,
            source_assignment_id=graph["room_assignments"],
        )
    )
    return candidate_object, publication_object


async def test_leader_gc_retries_failed_lease_and_preserves_referenced_and_fresh_objects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: LocalObjectStore,
) -> None:
    async with TestSession() as db:
        first = await seed_company(db, tmp_path / "seed", "first")
        second = await seed_company(db, tmp_path / "seed", "second")
        graph = await _graph(db, first)
        pinned = await _pinned(db, store, first, graph)
        fresh = await _lease(db, store, first, graph["rooms"], expires_in=2)
        orphan = await _lease(db, store, first, graph["rooms"])
        failed = await _lease(db, store, second, uuid4())
        same_company = await _lease(db, store, second, failed.room_id)
        await db.commit()
    orphan_path = store.root / room_file_objects.object_key(orphan)
    partial = orphan_path.with_name(f".{orphan.id}.{uuid4().hex}.part")
    partial.write_bytes(b"interrupted")
    fresh_path = store.root / room_file_objects.object_key(fresh)
    live_partial = fresh_path.with_name(f".{fresh.id}.{uuid4().hex}.part")
    live_partial.write_bytes(b"still-writing")
    delete = store.delete
    failing = True

    async def fail_one(key: str) -> None:
        if failing and key == room_file_objects.object_key(failed):
            raise ObjectStoreError("unavailable")
        await delete(key)

    seen_scopes = []
    sweep = room_file_objects.sweep_unlinked_files

    async def assert_scope(db: AsyncSession, *, tenant_id: UUID) -> int:
        assert db.info[SCOPE_INFO_KEY] == {"app.tenant_id": str(tenant_id)}
        seen_scopes.append(tenant_id)
        return await sweep(db, tenant_id=tenant_id)

    monkeypatch.setattr(room_file_objects, "sweep_unlinked_files", assert_scope)
    monkeypatch.setattr(store, "delete", fail_one)
    monkeypatch.setattr(scheduler, "async_session", TestSession)
    monkeypatch.setattr(
        scheduler_runtime, "scheduler_leader_is_healthy", AsyncMock(return_value=True)
    )
    await scheduler_runtime.run_leader_scheduler_job(LeaderSchedulerJobId.ORPHAN_ATTACHMENT_GC)
    assert set(seen_scopes) == {first.tenant_id, second.tenant_id}
    assert not orphan_path.exists() and not partial.exists()
    assert live_partial.exists()
    assert await store.exists(room_file_objects.object_key(failed))
    assert not await store.exists(room_file_objects.object_key(same_company))
    async with TestSession() as db:
        assert await db.get(RoomFileObject, orphan.id) is None
        assert await db.get(RoomFileObject, failed.id) is not None
    failing = False
    await scheduler_runtime.run_leader_scheduler_job(LeaderSchedulerJobId.ORPHAN_ATTACHMENT_GC)
    assert not await store.exists(room_file_objects.object_key(failed))
    async with TestSession() as db:
        assert set(await db.scalars(select(RoomFileObject.id))) == {
            item.id for item in (*pinned, fresh)
        }
    for item in (*pinned, fresh):
        assert await store.exists(room_file_objects.object_key(item))


async def test_result_retention_retires_only_the_private_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: LocalObjectStore,
) -> None:
    async with TestSession() as db:
        company = await seed_company(db, tmp_path / "seed", "source-retention")
        graph = await _graph(db, company)
        private, public = await _pinned(db, store, company, graph)
        await db.flush()
        result = (await db.scalars(select(RoomAssignmentResult))).one()
        await db.delete(result)
        # The source can expire before an object's initial staging TTL.
        private.cleanup_after = public.cleanup_after = datetime.now(UTC) + timedelta(hours=2)
        await db.commit()
    monkeypatch.setattr(scheduler, "async_session", TestSession)
    assert await scheduler.orphan_attachment_gc_run() == 1
    assert not await store.exists(room_file_objects.object_key(private))
    assert (
        await store.read_bytes(room_file_objects.object_key(public))
        == b"private-source-data-for-s17"
    )
    async with TestSession() as db:
        assert await db.scalar(select(RoomFileCandidate.id)) is None
        assert await db.scalar(select(RoomFilePublication.object_id)) == public.id


async def test_export_with_overlapping_store_and_purge_receipt_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: LocalObjectStore,
) -> None:
    async with TestSession() as db:
        company = await seed_company(db, tmp_path / "seed", "company")
        other = await seed_company(db, tmp_path / "seed", "other")
        graph = await _graph(db, company)
        private, public = await _pinned(db, store, company, graph)
        unlinked = await _lease(db, store, company, graph["rooms"])
        tenant = await db.get(Tenant, company.tenant_id)
        assert tenant
        tenant.status = "deletion_scheduled"
        tenant.deletion_due_at = datetime.now(UTC) - timedelta(days=1)
        await db.commit()

    # Same Room/object ids in a different tenant cannot be affected even by a resumed purge.
    other_key = room_file_object_key(other.tenant_id, private.room_id, private.id)
    await store.put_bytes(other_key, b"other tenant")
    tracked_path = store.root / room_file_objects.object_key(unlinked)
    partial = tracked_path.with_name(f".{unlinked.id}.{uuid4().hex}.part")
    partial.write_bytes(b"partial-never-admitted")
    ordinary = store.root / "tenants" / str(company.tenant_id) / "skills" / "ordinary.md"
    ordinary.parent.mkdir(parents=True)
    ordinary.write_bytes(b"ordinary content")
    target = tmp_path / "company.zip"
    # An older object root can still overlap the company tree after reconfiguration.
    monkeypatch.setattr(settings, "storage_local_root", str(tmp_path / "moved-store"))
    async with TestSession() as db:
        await write_archive(db, company.tenant_id, target)
    with zipfile.ZipFile(target) as archive:
        assert archive.read("files/company/data/skills/ordinary.md") == b"ordinary content"
        assert archive.read("tables/room_file_candidates.jsonl") == b""
        assert archive.read("tables/room_file_objects.jsonl") == b""
        assert (
            json.loads(archive.read("tables/room_file_versions.jsonl"))["storage_key"]
            == "<redacted>"
        )
        content = b"".join(archive.read(name) + name.encode() for name in archive.namelist())
    for token in (
        b"private-source-data-for-s17",
        b"private-file-name.txt",
        b"published-file-name.txt",
        b"partial-never-admitted",
        b"file-objects/",
        sha256(b"private-source-data-for-s17").hexdigest().encode(),
    ):
        assert token not in content
    delete = store.delete
    monkeypatch.setattr(store, "delete", AsyncMock(side_effect=ObjectStoreError("down")))
    assert await run_tenant_purge_job(maker=TestSession) == []
    async with TestSession() as db:
        receipt = await db.get(TenantPurge, company.tenant_id)
        assert receipt and receipt.status == "rows_deleted"
        assert await db.get(Tenant, company.tenant_id) is None
        assert {tuple(ids) for ids in receipt.cleanup["files"]["room_objects"]} == {
            (str(item.room_id), str(item.id)) for item in (private, public, unlinked)
        }
    monkeypatch.setattr(store, "delete", delete)
    await run_tenant_purge_job(maker=TestSession)
    async with TestSession() as db:
        receipt = await db.get(TenantPurge, company.tenant_id)
        assert receipt and receipt.status == "completed"
    for item in (private, public, unlinked):
        assert not await store.exists(room_file_objects.object_key(item))
    assert not partial.exists() and not ordinary.exists()
    assert await store.read_bytes(other_key) == b"other tenant"
