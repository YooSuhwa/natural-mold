"""Submit native Room commands and compare their public acknowledgements and durable effects."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select

if TYPE_CHECKING:
    from work_fixtures import WorkFixture


@dataclass(frozen=True, slots=True)
class Command:
    room_id: UUID
    request_id: UUID
    fields: dict[str, Any]

    @property
    def envelope(self) -> dict:
        operation = self.fields["operation"]
        return {
            "threadId": str(self.room_id),
            "runId": f"mctl1:{operation}:{self.request_id}",
            "protocolVersion": "1.0",
            "messages": [],
            "state": {},
            "tools": [],
            "context": [],
            "forwardedProps": {"moldy": {**self.fields, "clientRequestId": str(self.request_id)}},
        }

    @property
    def path(self) -> str:
        return f"/api/rooms/{self.room_id}/commands"

    async def send(self, client: httpx.AsyncClient) -> httpx.Response:
        return await client.post(
            self.path, json=self.envelope, headers={"Accept": "text/event-stream"}
        )

    def receipt(self, response: httpx.Response) -> dict:
        require_status(response, 200)
        if not response.headers["content-type"].startswith("text/event-stream"):
            raise AssertionError("The command did not return an AG-UI acknowledgement")
        frames = [
            json.loads(line[5:])
            for line in response.text.splitlines()
            if line.startswith("data:") and line[5:].strip() != "[DONE]"
        ]
        if [frame["type"] for frame in frames] != [
            "RUN_STARTED",
            "CUSTOM",
            "RUN_FINISHED",
        ]:
            raise AssertionError("A Room command returned extra, missing, or unsuccessful frames")
        first, custom, last = frames
        for boundary in (first, last):
            if (boundary["threadId"], boundary["runId"]) != (
                str(self.room_id),
                self.envelope["runId"],
            ):
                raise AssertionError("Command acknowledgement belongs to another room or command")
        receipt = custom["value"]
        if (custom["name"], receipt["clientRequestId"], receipt["operation"]) != (
            "moldy.command_receipt",
            str(self.request_id),
            self.fields["operation"],
        ):
            raise AssertionError("The acknowledgement does not identify the submitted command")
        UUID(receipt["receiptId"])
        if receipt.get("status") != "accepted" or any(
            key in receipt for key in ("text", "body", "instructions", "content", "reason")
        ):
            raise AssertionError("A Room acknowledgement must be accepted and body-free")
        return receipt


async def accepted(command: Command, client: httpx.AsyncClient) -> dict:
    return command.receipt(await command.send(client))


def post(room_id: UUID, text: str, agent: UUID | None = None) -> Command:
    return Command(
        room_id,
        uuid4(),
        {
            "operation": "room_post",
            "text": text,
            "audience": "room" if agent else "humans",
            "recipientIds": [{"kind": "agent", "id": str(agent)}] if agent else [],
        },
    )


def require_status(response: httpx.Response, status: int, code: str | None = None) -> None:
    actual_code = None
    if response.headers.get("content-type", "").startswith("application/json"):
        error = response.json().get("error")
        if isinstance(error, dict):
            actual_code = error.get("code")
    if response.status_code != status or (code and actual_code != code):
        raise AssertionError(
            f"Expected {status} {code or ''}, received {response.status_code} {actual_code or ''}"
        )


async def assignment_id(fx: WorkFixture, message: UUID) -> UUID:
    from app.models.room_work import RoomAssignment, RoomRequest

    async with fx.db() as db:
        query = (
            select(RoomAssignment.id)
            .join(RoomRequest, RoomRequest.id == RoomAssignment.request_id)
            .where(
                RoomAssignment.room_id == fx.room_id,
                RoomRequest.message_id == message,
                RoomAssignment.is_current,
            )
        )
        return (await db.scalars(query)).one()
