"""Build a version-pinned handoff with authenticated Rooms APIs and two real worker answers."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment
from file_s17_policy import base, upload
from office_collaboration_version_receipt import verify as verify_receipt
from room_http import checked
from timeline_client import command, command_input
from timeline_handoff import completed, successor_for
from timeline_stack import TimelineStack
from work_file_s17 import completed_candidate, file_worker
from work_fixtures import WorkFixture


async def _command(
    client: httpx.AsyncClient, room: WorkFixture, operation: str, **fields: Any
) -> tuple[dict, dict]:
    payload = command_input(room.room_id, operation, uuid4(), **fields)
    receipt, _ = await command(client, room.room_id, payload)
    return receipt, payload


async def _post(
    client: httpx.AsyncClient, room: WorkFixture, example: int, **fields: Any
) -> dict:
    receipt, _ = await _command(
        client,
        room,
        "room_post",
        text=f"E2E_ROOM_HANDOFF_SAMPLE {example}",
        audience="room",
        recipientIds=[{"kind": "agent", "id": str(room.agent_a)}],
        **fields,
    )
    return receipt


async def _published_answer(
    client: httpx.AsyncClient, room: WorkFixture, assignment: UUID
) -> RoomAssignmentResult:
    answer = await completed(room, assignment)
    if not answer.was_room_safe:
        await _command(
            client,
            room,
            "room_publish",
            assignmentId=str(assignment),
            resultId=str(answer.id),
            expectedVersion=answer.version,
        )
    return answer


async def _publish_file(
    client: httpx.AsyncClient, room: WorkFixture, assignment: UUID, number: int
) -> dict:
    answer = await completed(room, assignment)
    expected_bytes = f"Evidence item {number}.".encode()
    _, _, candidate = await completed_candidate(room, assignment)
    assert answer.body.encode() == expected_bytes
    assert candidate["version"] == number
    digest = hashlib.sha256(expected_bytes).hexdigest()
    assert candidate["sha256"] == digest
    url = f"{base(room)}/candidates/{candidate['id']}"
    preview = await checked(client, "GET", f"{url}/preview", 200)
    assert preview.content == expected_bytes
    public = (
        await checked(
            client,
            "POST",
            f"{url}/publish",
            201,
            json={"client_request_id": str(uuid4()), "sha256": digest},
        )
    ).json()
    assert public["id"] != candidate["id"] and public["sha256"] == digest
    return {
        "assignmentId": str(assignment),
        "resultId": str(answer.id),
        "resultVersion": answer.version,
        "resultBody": answer.body,
        "candidateFileId": candidate["file_id"],
        "candidateVersionId": candidate["id"],
        "candidateVersion": number,
        "publicVersionId": public["id"],
        "publicFileId": public["file_id"],
        "publicVersion": public["version"],
        "sha256": digest,
    }


async def _handoff(
    client: httpx.AsyncClient, room: WorkFixture, source_file: dict
) -> dict:
    post = await _post(client, room, 3, fileVersionIds=[source_file["publicVersionId"]])
    sender = UUID(post["assignmentIds"][0])
    answer = await _published_answer(client, room, sender)
    assert answer.body == "Evidence item 3."
    async with room.db() as db:
        task = (await db.get_one(RoomAssignment, sender)).task_id
    selected = {
        "resultId": str(answer.id),
        "version": answer.version,
        "purpose": "review",
    }
    receipt, sent = await _command(
        client,
        room,
        "room_assign",
        taskId=str(task),
        expectedAssignmentId=str(sender),
        agentId=str(room.agent_c),
        handoff=selected,
    )
    successor = await successor_for(room, sent)
    final = await _published_answer(client, room, successor)
    assert final.body == "Evidence item 3. Review pass 1."
    return {
        "receiptId": receipt["receiptId"],
        "expectedAssignmentId": str(sender),
        "taskId": str(task),
        "requestId": post["requestId"],
        "messageId": post["messageId"],
        "pinnedInputFileVersionId": source_file["publicVersionId"],
        "successorAssignmentId": str(successor),
        "successorResultId": str(final.id),
        "successorResultVersion": final.version,
        "successorBody": final.body,
        "toAgentId": str(room.agent_c),
        **selected,
    }


async def seed(room: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    """Return immutable IDs and digests from a dedicated, otherwise empty acceptance room."""
    async with (
        room.client() as requester,
        room.client("manager") as manager,
        room.client("outsider") as outsider,
        file_worker(stack.worker),
    ):
        post = await _post(
            requester, room, 1, fileVersionIds=[], resultFileFormat="markdown"
        )
        first = await _publish_file(requester, room, UUID(post["assignmentIds"][0]), 1)
        handoff = await _handoff(requester, room, first)
        edited, _ = await _command(
            requester,
            room,
            "room_edit",
            messageId=post["messageId"],
            expectedVersion=1,
            text="E2E_ROOM_HANDOFF_SAMPLE 2",
        )
        assert edited["messageVersion"] == 2
        retried, retry = await _command(
            requester,
            room,
            "room_retry",
            assignmentId=first["assignmentId"],
            messageId=post["messageId"],
            expectedVersion=2,
        )
        second = await _publish_file(
            requester, room, await successor_for(room, retry), 2
        )
        assert first["candidateFileId"] == second["candidateFileId"]
        assert first["sha256"] != second["sha256"]
        # Approving a private candidate creates a new public file. The editor's normal
        # replacement command creates revision two of the file pinned by the handoff.
        assert first["publicFileId"] != second["publicFileId"]
        replacement = (
            await upload(
                manager,
                base(room),
                "result.md",
                "text/markdown",
                second["resultBody"].encode(),
                201,
                **{"X-Room-File-Id": first["publicFileId"], "X-Expected-Version": "1"},
            )
        ).json()
        assert (
            replacement["file_id"],
            replacement["version"],
            replacement["sha256"],
        ) == (
            first["publicFileId"],
            2,
            second["sha256"],
        )
        for role, reader in (("requester", requester), ("manager", manager)):
            rows = (await checked(reader, "GET", base(room), 200)).json()["items"]
            by_id = {row["id"]: row for row in rows}
            for result in (first, second):
                row = by_id[result["publicVersionId"]]
                assert row["source_kind"] == "shared_result"
                assert row["related_assignment_id"] == (
                    result["assignmentId"] if role == "requester" else None
                )
                result[role + "RelatedAssignmentId"] = row["related_assignment_id"]
            for version_id, digest in (
                (first["publicVersionId"], first["sha256"]),
                (second["publicVersionId"], second["sha256"]),
                (replacement["id"], second["sha256"]),
            ):
                reply = await checked(
                    reader, "GET", f"{base(room)}/{version_id}/download", 200
                )
                assert hashlib.sha256(reply.content).hexdigest() == digest
        for result in (first, second):
            private_id = result["candidateVersionId"]
            await checked(
                manager, "GET", f"{base(room)}/candidates/{private_id}/preview", 404
            )
            await checked(
                outsider,
                "GET",
                f"{base(room)}/{result['publicVersionId']}/download",
                404,
            )

    data = {
        "roomId": str(room.room_id),
        "requestId": post["requestId"],
        "taskId": retried["taskId"],
        "messageId": post["messageId"],
        "messageVersions": [1, 2],
        "results": [first, second],
        "publicFileVersions": {
            "fileId": first["publicFileId"],
            "earlierVersionId": first["publicVersionId"],
            "laterVersionId": replacement["id"],
            "laterVersion": replacement["version"],
            "laterSource": "manager replacement from the second approved result file",
        },
        "handoff": handoff,
        "roles": {
            "requester": str(room.requester_id),
            "manager": str(room.manager_id),
            "outside": str(room.outsider_id),
        },
    }
    data["postgresql"] = await verify_receipt(room, data)
    return data
