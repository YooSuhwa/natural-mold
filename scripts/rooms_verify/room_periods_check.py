"""Check effective Room membership intervals against normal HTTP reads and writes."""

# ruff: noqa: S101 -- assertions are the acceptance criteria for this test.

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import httpx
import psycopg
from room_http import checked, give, list_rooms, revoke, roster


@dataclass(frozen=True)
class Period:
    id: UUID
    joined: datetime
    ended: datetime | None
    valid_until: datetime | None


def _periods(database: psycopg.Connection, room: str, user: str) -> list[Period]:
    rows = database.execute(
        """
        SELECT id, joined_at, ended_at, valid_until FROM room_member_periods
        WHERE room_id = %s AND user_id = %s
        ORDER BY joined_at, id
        """,
        (room, user),
    ).fetchall()
    return [Period(*row) for row in rows]


async def _group_membership(
    owner: httpx.AsyncClient, fixture: dict[str, Any], *, join: bool
) -> None:
    group_path = f"/api/orgs/{fixture['org_id']}/groups/{fixture['group_id']}"
    user = fixture["member"]["id"]
    group = await checked(owner, "GET", group_path, 200)
    headers = {"If-Match": group.headers["etag"]}
    if join:
        await checked(
            owner, "POST", f"{group_path}/members", 201, headers=headers, json={"user_id": user}
        )
    else:
        await checked(owner, "DELETE", f"{group_path}/members/{user}", 204, headers=headers)


async def _visible(member: httpx.AsyncClient, names: dict[str, str], expected: set[str]) -> None:
    ids = {item["id"] for item in await list_rooms(member)}
    assert ids.intersection(names) == expected, "Room list disagrees with effective grants"
    for room, name in names.items():
        granted = room in expected
        matches = {item["id"] for item in await list_rooms(member, search=name)}
        assert (room in matches) == granted, "Room search disagrees with effective grants"
        detail = await checked(member, "GET", f"/api/rooms/{room}", 200 if granted else 404)
        if granted:
            assert detail.json()["id"] == room
            assert detail.json()["name"] == name
            permissions = detail.json()["permissions"]
            assert "can_view" in permissions
            assert "can_manage_members" not in permissions


async def _sources(owner: httpx.AsyncClient, room: str, user: str, expected: set[str]) -> None:
    humans = (await roster(owner, room))["humans"]
    matches = [person for person in humans if person["user_id"] == user]
    assert len(matches) == int(bool(expected)), "Member missing, duplicated or no longer authorized"
    if matches:
        assert set(matches[0]["sources"]) == expected, "Incorrect membership grant paths"


async def verify_periods(
    owner: httpx.AsyncClient,
    member: httpx.AsyncClient,
    database: psycopg.Connection,
    fixture: dict[str, Any],
    room_a: str,
    room_b: str,
) -> tuple[str, dict[str, Any]]:
    user = fixture["member"]["id"]
    names = {}
    for room in (room_a, room_b):
        detail = (await checked(owner, "GET", f"/api/rooms/{room}", 200)).json()
        assert isinstance(detail["name"], str)
        assert detail["name"], "Expected a named test fixture"
        names[room] = detail["name"]
    assert names[room_a] != names[room_b]
    assert not _periods(database, room_a, user), "Expected no prior room A grant"
    prior_b = _periods(database, room_b, user)
    assert len(prior_b) == 1, "The earlier scope check must leave one historical room B interval"
    assert all(period.ended is not None for period in prior_b), "Room B access must have ended"
    await _visible(member, names, set())

    direct_a = await give(owner, "room", room_a, "user", user, "member")
    [first] = _periods(database, room_a, user)
    assert first.ended is None
    await _visible(member, names, {room_a})
    await _sources(owner, room_a, user, {"direct"})
    await checked(member, "PATCH", f"/api/rooms/{room_a}", 403, json={"response_mode": "suggest"})

    await give(owner, "room", room_b, "user", user, "member")
    history_b = _periods(database, room_b, user)
    assert history_b[:-1] == prior_b, "Room B rejoin changed prior history"
    assert history_b[-1].ended is None
    assert all(
        period.ended is not None and period.ended <= history_b[-1].joined for period in prior_b
    )
    await _visible(member, names, {room_a, room_b})

    group_a = await give(owner, "room", room_a, "group", fixture["group_id"], "member")
    await _group_membership(owner, fixture, join=True)
    assert _periods(database, room_a, user) == [first], "A second grant started a new period"
    assert _periods(database, room_b, user) == history_b
    await _sources(owner, room_a, user, {"direct", "group"})

    await revoke(owner, direct_a)
    assert _periods(database, room_a, user) == [first], "Removing one grant closed active access"
    assert _periods(database, room_b, user) == history_b
    await _sources(owner, room_a, user, {"group"})
    await _visible(member, names, {room_a, room_b})

    # The mutation must close the period even if the user never opens the room.
    await _group_membership(owner, fixture, join=False)
    [closed] = _periods(database, room_a, user)
    assert closed.id == first.id
    assert closed.joined == first.joined
    assert closed.ended is not None
    assert closed.ended >= first.joined
    await _visible(member, names, {room_b})
    await _sources(owner, room_a, user, set())
    assert _periods(database, room_b, user) == history_b

    await revoke(owner, group_a)
    new_direct_a = await give(owner, "room", room_a, "user", user, "member")
    previous, current = _periods(database, room_a, user)
    assert previous == closed
    assert current.id != first.id
    assert current.joined >= closed.ended
    assert current.ended is None
    assert _periods(database, room_b, user) == history_b
    await _sources(owner, room_a, user, {"direct"})
    await _visible(member, names, {room_a, room_b})
    return new_direct_a, {
        "room_a_periods": 2,
        "room_b_prior_closed_periods": len(prior_b),
        "room_b_new_periods": len(history_b) - len(prior_b),
        "room_b_total_periods": len(history_b),
        "direct_and_group_counted_once": True,
        "partial_loss_preserved_period": True,
        "last_loss_closed_before_member_read": True,
        "rejoin_started_new_period": True,
        "list_search_detail_agreed": True,
        "member_settings_write_status": 403,
    }
