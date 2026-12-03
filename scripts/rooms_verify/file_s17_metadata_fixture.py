"""Prepare a real reference version and verify its reader-specific file controls and origins."""

from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from typing import TYPE_CHECKING, Any
from uuid import UUID

from file_s17_policy import base, no_store, upload
from room_http import checked, give, revoke

if TYPE_CHECKING:
    import httpx
    from work_fixtures import Role, WorkFixture


async def _version(
    client: httpx.AsyncClient, room: WorkFixture, version_id: str
) -> dict:
    response = await checked(client, "GET", base(room), 200)
    no_store(response)
    rows = [row for row in response.json()["items"] if row["id"] == version_id]
    if len(rows) != 1:
        raise AssertionError("Expected one visible row for the immutable version")
    return rows[0]


async def _check_author(
    client: httpx.AsyncClient,
    room: WorkFixture,
    version: dict,
    kind: str,
    actor_id: UUID,
) -> str:
    source = await checked(client, "GET", f"/api/rooms/{room.room_id}/authors", 200)
    roster = source.json()["participants"]
    [entry] = [p for p in roster if p["kind"] == kind and p["id"] == str(actor_id)]
    author = version["author"]
    if not author or any(
        author[key] != entry[key] for key in ("id", "kind", "displayName")
    ):
        raise AssertionError(
            "The file did not identify its origin from this reader's roster"
        )
    if not entry["displayName"]:
        raise AssertionError("The source author has no display name")
    return entry["displayName"]


async def prepare_metadata_room(fx: WorkFixture) -> dict[str, Any]:
    room = await fx.sibling_room()
    path = f"/api/rooms/{room.room_id}"
    filename = "review-notes.md"
    content = b"A shared reference for the room reviewers."
    digest = sha256(content).hexdigest()
    async with room.client("manager") as manager:
        # A sibling already grants the requester member access. Replace that single
        # direct grant so the browser exercises an editor distinct from the owner.
        await revoke(manager, room.room_grant_id)
        await give(
            manager, "room", str(room.room_id), "user", str(room.requester_id), "editor"
        )
        await give(
            manager, "room", str(room.room_id), "user", str(room.outsider_id), "member"
        )
        first = (
            await upload(manager, base(room), filename, "text/markdown", content, 201)
        ).json()
    if (first["version"], first["sha256"], first["name"]) != (1, digest, filename):
        raise AssertionError(
            "Reference upload returned another version, digest or name"
        )
    roles: tuple[tuple[Role, bool, bool], ...] = (
        ("manager", True, True),
        ("requester", True, False),
        ("outsider", False, False),
    )
    author_name = ""
    for role, edits, withdraws in roles:
        async with room.client(role) as client:
            permissions = (await checked(client, "GET", path, 200)).json()[
                "permissions"
            ]
            if ("can_edit_room" in permissions, "can_revoke" in permissions) != (
                edits,
                withdraws,
            ):
                raise AssertionError(
                    f"Unexpected {role} room edit or revoke permission"
                )
            row = await _version(client, room, first["id"])
            if (
                row["source_kind"] != "reference"
                or row["related_assignment_id"] is not None
                or row["can_revoke"] is not withdraws
                or row["created_at"] != first["created_at"]
                or datetime.fromisoformat(row["created_at"]).tzinfo is None
            ):
                raise AssertionError(
                    f"Incorrect reference provenance or permissions for {role}"
                )
            name = await _check_author(client, room, row, "user", room.manager_id)
            if role == "requester":
                author_name = name
    return {
        "room_id": str(room.room_id),
        "filename": filename,
        "v1": first["id"],
        "digest": digest,
        "created_at": first["created_at"],
        "author_name": author_name,
        "editor_id": str(room.requester_id),
        "manager_id": str(room.manager_id),
        "reader_id": str(room.outsider_id),
    }


async def verify_result_metadata(
    fx: WorkFixture, public_id: str, assignment_id: UUID
) -> dict[str, Any]:
    """Read the existing S17 model-produced publication before its source is swept."""
    roles: tuple[Role, ...] = ("requester", "manager", "outsider")
    author_name = ""
    created_at = ""
    for role in roles:
        async with fx.client(role) as client:
            row = await _version(client, fx, public_id)
            expected_link = str(assignment_id) if role == "requester" else None
            if (
                row["source_kind"] != "shared_result"
                or row["related_assignment_id"] != expected_link
            ):
                raise AssertionError(
                    f"Result provenance or assignment visibility differs for {role}"
                )
            name = await _check_author(client, fx, row, "agent", fx.agent_a)
            if role == "requester":
                author_name = name
                created_at = row["created_at"]
    return {
        "source_kind": "shared_result",
        "agent_name": author_name,
        "created_at": created_at,
        "assignment_id": str(assignment_id),
        "requester_assignment_link": True,
        "manager_assignment_link": False,
        "reader_assignment_link": False,
    }
