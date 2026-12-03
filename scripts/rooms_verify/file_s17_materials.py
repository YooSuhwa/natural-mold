"""Verify selected input bytes over real model HTTP before and after a file revocation."""

# ruff: noqa: S101 -- assertions are the acceptance criteria.
from __future__ import annotations

import asyncio
import os
import signal
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from app.models.room_file import RoomFileCandidate
from app.models.room_work import RoomAssignment
from file_s17_policy import base, saved_state, upload
from file_s17_provider import MATERIAL_REQUEST, MATERIAL_V1, MATERIAL_V2, UNSELECTED
from room_http import checked
from sqlalchemy import select
from timeline_client import command, command_input
from work_runtime import wait_run

if TYPE_CHECKING:
    from file_s17_provider import FileProvider
    from work_fixtures import WorkFixture
    from work_processes import WorkProcesses


async def verify_materials(fx: WorkFixture, workers: WorkProcesses, provider: FileProvider) -> dict:
    room = await fx.sibling_room()
    url = base(room)
    async with room.client("manager") as manager, room.client() as requester:
        first = (
            await upload(manager, url, "inventory.txt", "text/plain", MATERIAL_V1.encode(), 201)
        ).json()
        second = (
            await upload(
                manager,
                url,
                "inventory.txt",
                "text/plain",
                MATERIAL_V2.encode(),
                201,
                **{"X-Room-File-Id": first["file_id"], "X-Expected-Version": "1"},
            )
        ).json()
        assert second["version"] == 2
        assert first["file_id"] == second["file_id"]
        assert second["id"] != first["id"]
        await upload(manager, url, "unselected.md", "text/markdown", UNSELECTED.encode(), 201)
        fields = {
            "audience": "room",
            "text": MATERIAL_REQUEST,
            "fileVersionIds": [first["id"]],
            "recipientIds": [{"kind": "agent", "id": str(room.agent_a)}],
        }
        initial = command_input(room.room_id, "room_post", uuid4(), **fields)
        receipt, _ = await command(requester, room.room_id, initial)
        _, _, status = await wait_run(room, UUID(receipt["requestId"]))
        assert status == "completed"
        assert provider.model_sends == [1, 2, 3]
        contacts = provider.contacts
        # Keep the real worker registered, then resume it only after revocation commits.
        [worker] = [p for p in workers.history if p["role"] == "worker" and not p.get("stopped")]
        os.kill(worker["pid"], signal.SIGSTOP)
        try:
            queued = command_input(room.room_id, "room_post", uuid4(), **fields)
            pending, _ = await command(requester, room.room_id, queued)
            await checked(
                manager,
                "DELETE",
                f"{url}/{first['id']}",
                204,
                headers={"X-Client-Request-Id": str(uuid4())},
            )
        finally:
            os.kill(worker["pid"], signal.SIGCONT)
        [assignment_id] = pending["assignmentIds"]
        async with asyncio.timeout(100):
            while True:
                async with room.db() as db:
                    assignment = await db.get_one(RoomAssignment, UUID(assignment_id))
                    if assignment.status in {"canceled", "failed", "rejected"}:
                        break
                    assert assignment.status != "completed"
                await asyncio.sleep(0.15)
        assert provider.contacts == contacts
        before = await saved_state(room)
        denied = command_input(room.room_id, "room_post", uuid4(), **fields)
        await checked(requester, "POST", f"/api/rooms/{room.room_id}/commands", 404, json=denied)
        assert await saved_state(room) == before
        async with room.db() as db:
            assert not (
                await db.scalars(
                    select(RoomFileCandidate.id).where(RoomFileCandidate.room_id == room.room_id)
                )
            ).all()
        assert provider.contacts == contacts
    return {
        "selected_model_input_version": 1,
        "current_file_version": 2,
        "unselected_file_in_model": False,
        "candidates_without_file_request": 0,
        "model_contacts_after_revoke": 0,
        "revoked_resubmit": 404,
    }
