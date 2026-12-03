"""Create a sibling room and two public revisions for the settings browser journey."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from file_s17_policy import base, upload

if TYPE_CHECKING:
    from work_fixtures import WorkFixture


async def prepare_instruction_room(fx: WorkFixture) -> dict[str, Any]:
    room = await fx.sibling_room()
    name = "room-instruction-guide.txt"
    async with room.client("manager") as manager:
        first = (
            await upload(
                manager, base(room), name, "text/plain", b"Approved earlier guidance.", 201
            )
        ).json()
        second = (
            await upload(
                manager,
                base(room),
                name,
                "text/plain",
                b"Approved revised guidance.",
                201,
                **{"X-Room-File-Id": first["file_id"], "X-Expected-Version": "1"},
            )
        ).json()
    if first["file_id"] != second["file_id"] or (first["version"], second["version"]) != (1, 2):
        raise AssertionError("Expected two distinct versions of the same publicly registered file")
    if first["id"] == second["id"] or first["sha256"] == second["sha256"]:
        raise AssertionError("File revision identities or verified bytes unexpectedly coincide")
    return {"room_id": str(room.room_id), "filename": name, "v1": first["id"], "v2": second["id"]}
