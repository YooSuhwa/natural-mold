"""An opted-in physical Room result becomes one requester-only file through a durable job."""

from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from app.services.room_result_recovery import recover_room_result
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.rooms.test_room_result_publication import _envelope, _finish, _publish

from app.authz.conversation_agent_checks import bind_request_authz
from app.database import tenant_session
from app.exceptions import AppError
from app.jobs.service import owned_job
from app.jobs.worker import Worker
from app.models.job import Job
from app.models.room_file import RoomFileCandidate, RoomFileObject
from app.services.room_file_candidates import candidate_content
from app.services.room_file_materials import pin_file_output, pin_message_files
from app.services.room_file_publications import (
    file_content,
    publish_candidate,
    register_file,
    revoke_file,
)
from app.services.room_generated_result import FILE_RESULT_JOB
from app.storage.object_store import LocalObjectStore
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import direct_work_authz


@pytest.mark.usefixtures("room_share_sessions")
@pytest.mark.parametrize("revoked", [False, True])
async def test_file_job_uses_only_the_committed_winning_result(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, revoked: bool
) -> None:
    monkeypatch.setattr("app.storage.object_store._STORE", LocalObjectStore(tmp_path / "objects"))
    answer = "검토 완료.\n"
    case = await _finish(db, monkeypatch, mode="per_user", answer=answer)
    rows = case.rows
    await pin_file_output(
        db,
        rows.actor,
        room_id=rows.room.id,
        message_id=rows.request.message_id,
        message_version=1,
        result_file_format="markdown",
    )
    await db.commit()
    result_id = await recover_room_result(rows.actor, rows.run.id)
    assert result_id is not None
    assert await recover_room_result(rows.actor, rows.run.id) == result_id
    [receipt] = (await db.scalars(select(Job).where(Job.type == FILE_RESULT_JOB))).all()
    assert (receipt.resource_id, receipt.payload, receipt.actor_id) == (str(result_id), {}, None)
    with pytest.raises(AppError) as missing:
        await owned_job(db, receipt.id, rows.actor)
    assert missing.value.status == 404
    if revoked:
        rows.period.ended_at = datetime.now(UTC)
    await db.commit()

    worker = Worker(maker=TestSession, types=(FILE_RESULT_JOB,), concurrency=1)
    assert await worker.run_once() == 1
    await worker.drain()
    async with tenant_session(rows.actor, maker=TestSession) as verify:
        job = await verify.get_one(Job, receipt.id)
        assert job.result == {"saved": not revoked}, (job.state, job.error_code)
        candidates = (await verify.scalars(select(RoomFileCandidate))).all()
        if revoked:
            assert candidates == []
            assert not await verify.scalar(select(func.count()).select_from(RoomFileObject))
            return
        [candidate] = candidates
        assert (candidate.name, candidate.version, candidate.result_id, candidate.sha256) == (
            "result.md",
            1,
            result_id,
            sha256(answer.encode()).hexdigest(),
        )
        assert (candidate.assignment_id, candidate.run_id, candidate.member_period_id) == (
            rows.assignment.id,
            rows.run.id,
            rows.period.id,
        )
        checked = await candidate_content(
            verify, rows.actor, room_id=rows.room.id, version_id=candidate.id, authz=case.authz
        )
        assert checked.content == answer.encode()
        with pytest.raises(AppError) as hidden:
            await candidate_content(
                verify, case.reader, room_id=rows.room.id, version_id=candidate.id, authz=case.authz
            )
        assert hidden.value.status == 404
        # The file commit survived a worker crash before job completion was acknowledged.
        job.state, job.result = "queued", None
        await verify.commit()
    assert await worker.run_once() == 1
    await worker.drain()
    async with tenant_session(rows.actor, maker=TestSession) as verify:
        assert (await verify.get_one(Job, receipt.id)).result == {"saved": True}
        assert (await verify.scalars(select(RoomFileCandidate.id))).all() == [candidate.id]
        assert await verify.scalar(select(func.count()).select_from(RoomFileObject)) == 1
        published, created = await publish_candidate(
            verify,
            rows.actor,
            room_id=rows.room.id,
            candidate_id=candidate.id,
            command_id=uuid4(),
            expected_sha256=candidate.sha256,
            authz=case.authz,
        )
        assert created and published.sha256 == candidate.sha256

    moderator = direct_work_authz(
        rows.room,
        [rows.agent],
        extra=[
            (f"user:{case.reader.user_id}", permission, f"room:{rows.room.id}")
            for permission in ("can_view", "can_moderate")
        ],
    )
    await _publish(
        case.reader,
        moderator,
        rows.room.id,
        _envelope(
            rows.room.id,
            {
                "operation": "room_hide",
                "clientRequestId": str(uuid4()),
                "messageId": str(rows.request.message_id),
                "expectedVersion": 1,
                "reason": "personal_data",
            },
        ),
    )
    async with tenant_session(rows.actor, maker=TestSession) as verify:
        with pytest.raises(AppError) as withdrawn:
            await candidate_content(
                verify, rows.actor, room_id=rows.room.id, version_id=candidate.id, authz=case.authz
            )
        assert withdrawn.value.status == 404
        shared = await file_content(
            verify, case.reader, room_id=rows.room.id, version_id=published.id, authz=case.authz
        )
        assert shared.content == answer.encode() and shared.sha256 == published.sha256


@pytest.mark.usefixtures("room_share_sessions")
async def test_withdrawn_source_file_stops_terminal_file_detector(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.storage.object_store._STORE", LocalObjectStore(tmp_path / "objects"))
    rows = (await _finish(db, monkeypatch, mode="per_user")).rows
    room_ref = f"room:{rows.room.id}"
    authz = direct_work_authz(
        rows.room,
        [rows.agent],
        extra=[
            (f"user:{rows.actor.user_id}", verb, room_ref)
            for verb in ("can_edit_room", "can_revoke")
        ],
    )
    await bind_request_authz(authz)
    file, _ = await register_file(
        db,
        rows.actor,
        room_id=rows.room.id,
        command_id=uuid4(),
        filename="draft.txt",
        media_type="text/plain",
        content=b"reference",
        authz=authz,
    )
    await pin_message_files(
        db,
        rows.actor,
        room_id=rows.room.id,
        message_id=rows.request.message_id,
        message_version=1,
        file_version_ids=[file.id],
        authz=authz,
    )
    await pin_file_output(
        db,
        rows.actor,
        room_id=rows.room.id,
        message_id=rows.request.message_id,
        message_version=1,
        result_file_format="text",
    )
    await db.commit()
    assert await recover_room_result(rows.actor, rows.run.id)
    await revoke_file(
        db, rows.actor, room_id=rows.room.id, version_id=file.id, command_id=uuid4(), authz=authz
    )
    inspect = AsyncMock(side_effect=AssertionError("withdrawn content reached the file detector"))
    monkeypatch.setattr("app.services.room_generated_result.inspect_room_file", inspect)
    worker = Worker(maker=TestSession, types=(FILE_RESULT_JOB,), concurrency=1)
    assert await worker.run_once() == 1
    await worker.drain()
    inspect.assert_not_awaited()
    async with tenant_session(rows.actor, maker=TestSession) as verify:
        job = (await verify.scalars(select(Job).where(Job.type == FILE_RESULT_JOB))).one()
        assert job.result == {"saved": False}
        assert not await verify.scalar(select(func.count()).select_from(RoomFileCandidate))
