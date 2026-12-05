"""Reconcile the browser's pinned handoff source with immutable Rooms records."""

from __future__ import annotations

from hashlib import sha256
from typing import TYPE_CHECKING, Any
from uuid import UUID

from app.models.room import RoomFileVersion
from app.models.room_file import RoomFileCandidate, RoomFilePublication, RoomMessageFile
from app.models.room_journal import RoomCommandReceipt
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment
from app.models.room_work_command import RoomWorkCommand
from sqlalchemy import select

if TYPE_CHECKING:
    from app.models.room import _RoomChild
    from sqlalchemy import ColumnElement, Select
    from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, data: dict[str, Any]) -> dict[str, Any]:
    """Read the original command, selected result and file publication order as requester."""
    handoff = data["handoff"]
    files = data["publicFileVersions"]
    assert UUID(data["roomId"]) == fx.room_id
    assert UUID(data["roles"]["requester"]) == fx.requester_id

    def scoped[T: _RoomChild](model: type[T]) -> Select[tuple[T]]:
        return select(model).where(
            model.room_id == fx.room_id,
            model.tenant_id == fx.tenant_id,
            model.org_id == fx.org_id,
        )

    async with fx.db("requester") as db:

        async def one[T: _RoomChild](model: type[T], *where: ColumnElement[bool]) -> T:
            return (await db.scalars(scoped(model).where(*where))).one()

        receipt = await one(
            RoomCommandReceipt,
            RoomCommandReceipt.id == UUID(handoff["receiptId"]),
            RoomCommandReceipt.actor_user_id == fx.requester_id,
            RoomCommandReceipt.operation == "room_assign",
        )
        command = await one(
            RoomWorkCommand,
            RoomWorkCommand.actor_user_id == fx.requester_id,
            RoomWorkCommand.client_request_id == receipt.command_id,
        )
        assert (command.operation, command.status) == ("reassign", "applied")
        assert command.snapshot["handoff"] == {
            "resultId": handoff["resultId"],
            "version": handoff["version"],
            "purpose": handoff["purpose"],
        }
        assert str(command.result_assignment_id) == handoff["successorAssignmentId"]
        assert str(command.expected_assignment_id) == handoff["expectedAssignmentId"]
        assert str(command.target_agent_id) == handoff["toAgentId"]
        assert (str(command.task_id), str(command.request_id)) == (
            handoff["taskId"],
            handoff["requestId"],
        )
        assert receipt.result
        assert receipt.result["taskId"] == handoff["taskId"]

        sender = await one(
            RoomAssignment, RoomAssignment.id == command.expected_assignment_id
        )
        source = await one(
            RoomAssignmentResult,
            RoomAssignmentResult.assignment_id == sender.id,
            RoomAssignmentResult.id == UUID(handoff["resultId"]),
        )
        assert source.version == handoff["version"]
        assert source.was_room_safe or source.approved_receipt_id
        assert str(sender.input_message_id) == handoff["messageId"]
        selected_file = await one(
            RoomMessageFile,
            RoomMessageFile.message_id == sender.input_message_id,
            RoomMessageFile.message_version == sender.input_version,
        )
        assert (
            str(selected_file.file_version_id)
            == handoff["pinnedInputFileVersionId"]
            == files["earlierVersionId"]
        )

        versions = (
            await db.scalars(
                scoped(RoomFileVersion)
                .where(RoomFileVersion.file_id == UUID(files["fileId"]))
                .order_by(RoomFileVersion.version)
            )
        ).all()
        assert [v.version for v in versions] == [1, 2]
        assert [str(v.id) for v in versions] == [
            files["earlierVersionId"],
            files["laterVersionId"],
        ]
        times = []
        digests = []
        for version, observed in zip(versions, data["results"], strict=True):
            candidate = await one(
                RoomFileCandidate,
                RoomFileCandidate.id == UUID(observed["candidateVersionId"]),
            )
            assert str(candidate.result_id) == observed["resultId"]
            assert str(candidate.assignment_id) == observed["assignmentId"]
            assert candidate.requester_id == fx.requester_id
            assert candidate.version == version.version
            publication = await one(
                RoomFilePublication, RoomFilePublication.id == version.id
            )
            if version.version == 1:
                owner, operation = fx.requester_id, "room_publish_file"
                assert publication.source_candidate_id == candidate.id
                assert publication.source_assignment_id == candidate.assignment_id
            else:
                owner, operation = fx.manager_id, "room_register_file"
                assert publication.source_candidate_id is None
            assert version.created_by == publication.approved_by == owner
            saved = await one(
                RoomCommandReceipt,
                RoomCommandReceipt.id == publication.receipt_id,
                RoomCommandReceipt.actor_user_id == owner,
                RoomCommandReceipt.operation == operation,
            )
            assert saved.result == {
                "fileId": str(version.file_id),
                "fileVersionId": str(version.id),
                "version": version.version,
            }
            digest = sha256(observed["resultBody"].encode()).hexdigest()
            assert (
                publication.sha256 == candidate.sha256 == observed["sha256"] == digest
            )
            times.append(saved.created_at)
            digests.append(digest)

        assert digests[0] != digests[1]
        assert times[0] < receipt.created_at <= times[1]
        return {
            "roomId": str(fx.room_id),
            "handoffReceiptId": str(receipt.id),
            "pinnedResultId": str(source.id),
            "pinnedResultVersion": source.version,
            "pinnedFileVersionId": str(selected_file.file_version_id),
            "latestFileVersionId": str(versions[1].id),
            "version1PublishedAt": times[0].isoformat(),
            "handoffAcceptedAt": receipt.created_at.isoformat(),
            "version2PublishedAt": times[1].isoformat(),
            "sha256ByVersion": digests,
        }
