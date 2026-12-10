"""Prepare real room lists and separate mutable rooms for the Office landing page."""

from uuid import uuid4

import httpx
from room_http import checked, give, list_rooms, login, roster
from timeline_client import command, command_input
from work_fixture_seed import seed_identities

_HOME = {
    "regular": "오피스 홈 · 기획실",
    "empty": "오피스 홈 · 빈 사무실",
    "overflow": "오피스 홈 · 여덟 직원",
    "archived": "오피스 홈 · 보관한 룸",
    "deleted": "오피스 홈 · 삭제한 룸",
}
_LIFECYCLE = {
    "archive_target": "오피스 생명주기 · 보관 검수",
    "delete_target": "오피스 생명주기 · 삭제 검수",
}


async def _named_rooms(owner: httpx.AsyncClient, titles: dict[str, str]) -> dict[str, str]:
    rooms = {}
    for key, title in titles.items():
        created = await checked(owner, "POST", "/api/rooms", 201, json={"request_id": str(uuid4())})
        room = created.json()["id"]
        current = (await checked(owner, "GET", f"/api/rooms/{room}", 200)).json()
        await command(
            owner,
            room,
            command_input(
                room,
                "room_metadata",
                uuid4(),
                field="name",
                text=title,
                expectedVersion=current["metadata_version"],
            ),
        )
        rooms[key] = room
    return rooms


async def _populate_home(owner: httpx.AsyncClient, rooms: dict[str, str], model: str) -> None:
    employees = []
    for index in range(1, 9):
        created = await checked(
            owner,
            "POST",
            "/api/agents",
            201,
            json={
                "name": f"좌석 검수 {index}",
                "system_prompt": "오피스 홈의 직원 명단을 확인합니다.",
                "model_id": model,
                "identity_mode": "fixed",
            },
        )
        employees.append(created.json()["id"])
    for room, count in (("regular", 2), ("overflow", 8), ("archived", 1)):
        for employee in employees[:count]:
            await checked(
                owner,
                "POST",
                f"/api/rooms/{rooms[room]}/agents",
                201,
                json={"agent_id": employee, "role": "member"},
            )
        current = await roster(owner, rooms[room])
        if {row["agent_id"] for row in current["agents"]} != set(employees[:count]):
            raise AssertionError(f"The {room} room must contain its assigned employees")
    await checked(owner, "POST", f"/api/rooms/{rooms['archived']}/archive", 200)
    await checked(owner, "DELETE", f"/api/rooms/{rooms['deleted']}", 204)


async def _directory(api_base: str, *, home: bool) -> dict:
    identities = await seed_identities(api_base, office=True)
    accounts, org = identities.accounts, str(identities.org_id)
    names = _HOME if home else _LIFECYCLE
    async with httpx.AsyncClient(base_url=api_base, timeout=30, trust_env=False) as owner:
        await login(owner, accounts["manager"], org)
        rooms = await _named_rooms(owner, names)
        if home:
            await _populate_home(owner, rooms, str(identities.model_id))
        granted = {rooms["regular"]} if home else set(rooms.values())
        for room in granted:
            await give(owner, "room", room, "user", accounts["requester"]["id"], "member")
    active = (
        {rooms[key] for key in ("regular", "empty", "overflow")} if home else set(rooms.values())
    )
    expected = {"manager": active, "requester": granted, "outsider": set()}
    for role, account in accounts.items():
        async with httpx.AsyncClient(base_url=api_base, timeout=30, trust_env=False) as actor:
            await login(actor, account, org)
            current = {row["id"]: row["name"] for row in await list_rooms(actor)}
            if current != {
                room: names[key] for key, room in rooms.items() if room in expected[role]
            }:
                raise AssertionError(f"The {role} room list must exactly match the named fixtures")
            if home:
                archived_status = 200 if role == "manager" else 404
                await checked(actor, "GET", f"/api/rooms/{rooms['archived']}", archived_status)
                await checked(actor, "GET", f"/api/rooms/{rooms['deleted']}", 404)
    return {
        "tenant_id": str(identities.tenant_id),
        "org_id": org,
        "accounts": accounts,
        "room_ids": rooms,
        "room_names": names,
    }


async def directory_fixtures(api_base: str) -> tuple[dict, dict]:
    """Keep list/search assertions independent from the archive/delete/restore scenario."""
    return await _directory(api_base, home=True), await _directory(api_base, home=False)
