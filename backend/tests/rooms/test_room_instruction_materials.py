"""Room assignments use the approved files on their own message and instruction revisions."""

from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.org_context import OrgContext
from app.authz.room_execution_scope import room_context_for_input, room_context_for_run
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.config import settings
from app.exceptions import NotFoundError
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomDelivery
from app.services import room_file_objects
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from app.services.room_file_materials import (
    assignment_file_ids,
    read_assignment_file,
    room_result_sources_public,
)
from app.services.room_result_grade import assignment_output_eligible
from app.storage.object_store import LocalObjectStore
from tests.authz.d04_support import allow
from tests.rooms.direct_work_fixture import direct_work_authz, make_direct_work
from tests.rooms.test_room_file_publications import _authorize_client
from tests.rooms.test_room_metadata_commands import _input, _result


@dataclass
class Materials:
    client: AsyncClient
    room_id: UUID
    agent_id: UUID
    actor: OrgContext
    authz: AuthzService
    csrf: str

    @property
    def base(self) -> str:
        return f"/api/rooms/{self.room_id}"

    async def upload(self, name: str) -> UUID:
        response = await self.client.post(
            f"{self.base}/files",
            content=f"Reviewed {name}".encode(),
            headers={
                "Content-Type": "text/plain",
                "X-Room-Filename": name,
                "X-Client-Request-Id": str(uuid4()),
                "X-CSRF-Token": self.csrf,
            },
        )
        assert response.status_code == 201, response.text
        return UUID(response.json()["id"])

    async def command(self, operation: str, **fields: object) -> Response:
        return await self.client.post(
            f"{self.base}/commands",
            json=_input(
                str(self.room_id),
                {"operation": operation, "clientRequestId": str(uuid4()), **fields},
            ),
            headers={"X-CSRF-Token": self.csrf},
        )

    async def instructions(self, expected: int, files: list[UUID]) -> Response:
        return await self.command(
            "room_instructions",
            expectedVersion=expected,
            text=f"Follow brief {expected + 1}",
            fileVersionIds=[str(id_) for id_ in files],
        )

    async def post(self, files: list[UUID]) -> Response:
        return await self.command(
            "room_post",
            audience="room",
            text="Summarize the approved references.",
            recipientIds=[{"kind": "agent", "id": str(self.agent_id)}],
            fileVersionIds=[str(id_) for id_ in files],
        )


@pytest.fixture
async def materials(
    raw_client: AsyncClient,
    raw_test_app: FastAPI,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Materials:
    work = await make_direct_work(db)
    ref = f"room:{work.room.id}"
    agent = work.agents[0]
    authz = direct_work_authz(
        work.room,
        work.agents,
        extra=allow(
            ("can_edit_room", ref), ("can_revoke", ref), ("can_use", f"llm_model:{agent.model_id}")
        ),
    )
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: authz)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr(room_file_objects, "get_object_store", lambda: LocalObjectStore(tmp_path))
    await bind_request_authz(authz)
    return Materials(
        raw_client,
        work.room.id,
        agent.id,
        work.actor,
        authz,
        _authorize_client(raw_client, work.actor),
    )


async def _accepted(db: AsyncSession, response: Response) -> RoomAssignment:
    result = _result(response)
    ids = result["assignmentIds"]
    assert isinstance(ids, list) and len(ids) == 1
    return await db.get_one(RoomAssignment, UUID(ids[0]))


async def _public_sources(db: AsyncSession, scope: Materials, assignment: RoomAssignment) -> bool:
    assert assignment.input_message_id and assignment.input_version
    return await room_result_sources_public(
        db,
        scope.actor,
        room_id=scope.room_id,
        message_id=assignment.input_message_id,
        message_version=assignment.input_version,
        instruction_version_id=assignment.instruction_version_id,
        authz=scope.authz,
    )


async def test_instruction_revision_is_pinned_and_withdrawal_narrows_the_result(
    db: AsyncSession,
    materials: Materials,
) -> None:
    original, shared, explicit, updated = [
        await materials.upload(name)
        for name in ("plan.txt", "common.txt", "request.txt", "update.txt")
    ]
    _result(await materials.instructions(0, [original, shared]))
    first = await _accepted(db, await materials.post([explicit, shared]))
    assert first.instruction_version_id is not None
    assert first.room_output_public_eligible

    _result(await materials.instructions(1, [updated]))
    second = await _accepted(db, await materials.post([explicit]))
    assert second.instruction_version_id is not None
    assert second.instruction_version_id != first.instruction_version_id
    assert await assignment_file_ids(db, materials.actor, assignment=first) == tuple(
        sorted([original, shared, explicit])
    )
    assert await assignment_file_ids(db, materials.actor, assignment=second) == tuple(
        sorted([updated, explicit])
    )
    first_request = await db.get_one(RoomRequest, first.request_id)
    second_request = await db.get_one(RoomRequest, second.request_id)
    assert await _public_sources(db, materials, first)
    assert await _public_sources(db, materials, second)
    assert await assignment_output_eligible(db, second, second_request)
    input_id = await db.scalar(
        select(RoomDelivery.input_id).where(RoomDelivery.assignment_id == first.id)
    )
    assert input_id is not None
    queued = await room_context_for_input(
        db, input_id, actor=materials.actor, authz=materials.authz
    )
    claim = await claim_next_input(db, conversation_id=queued.conversation_id, context=queued)
    assert claim is not None
    await transition_run(db, claim.run, "running")
    await db.commit()
    await db.refresh(first)
    await db.refresh(claim.run)
    assert (first.status, first.wait_reason, first.hold_reason) == ("running", None, None)
    assert claim.run.status == "running" and claim.run.is_active
    ctx = await room_context_for_run(db, claim.run.id, actor=materials.actor, authz=materials.authz)
    assert await read_assignment_file(db, ctx, version_id=original) == (
        "plan.txt",
        b"Reviewed plan.txt",
    )
    assert await read_assignment_file(db, ctx, version_id=explicit) == (
        "request.txt",
        b"Reviewed request.txt",
    )
    with pytest.raises(NotFoundError):
        await read_assignment_file(db, ctx, version_id=updated)
    await db.commit()

    withdrawal = await materials.client.delete(
        f"{materials.base}/files/{updated}",
        headers={"X-CSRF-Token": materials.csrf, "X-Client-Request-Id": str(uuid4())},
    )
    assert withdrawal.status_code == 204, withdrawal.text
    detail = await materials.client.get(materials.base)
    assert detail.status_code == 200, detail.text
    assert detail.json()["instruction_version"] == 2
    assert detail.json()["instruction_file_version_ids"] == []
    assert not await _public_sources(db, materials, second)
    assert not await assignment_output_eligible(db, second, second_request)
    assert await assignment_output_eligible(db, first, first_request)
    rejected = await materials.post([])
    assert rejected.status_code == 404, rejected.text
    assert (await materials.instructions(2, [updated])).status_code == 404
    assert await db.scalar(select(func.count()).select_from(RoomAssignment)) == 2


async def test_sixteen_distinct_files_can_be_shared_between_both_inputs(
    db: AsyncSession,
    materials: Materials,
) -> None:
    versions = [await materials.upload(f"notes-{index}.txt") for index in range(17)]
    # Both sets fit their own command limits; nine and eight selections overlap once.
    _result(await materials.instructions(0, versions[:9]))
    accepted = await _accepted(db, await materials.post(versions[8:16]))
    assert await assignment_file_ids(db, materials.actor, assignment=accepted) == tuple(
        sorted(versions[:16])
    )
    too_many = await materials.post(versions[8:17])
    assert too_many.status_code == 422, too_many.text
    assert too_many.json()["error"]["code"] == "ROOM_FILE_SELECTION_INVALID"
    assert await db.scalar(select(func.count()).select_from(RoomAssignment)) == 1
    assert await db.scalar(select(func.count()).select_from(RoomRequest)) == 1
