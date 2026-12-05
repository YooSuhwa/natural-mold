"""Provision isolated Rooms for the six-seat office and existing employee journeys."""

from dataclasses import replace
from uuid import UUID

import httpx
from room_http import checked, give
from timeline_answer import ASK_MARKER, awaited_question
from timeline_client import post
from timeline_office_live_roles import room_observer
from work_fixtures import PROMPT, Role, WorkFixture, _make_room, build_fixture

_OUTFIT = {
    "tint": "#6b438b",
    "shape": "mini",
    "top": "flower",
    "head": "mailcap",
    "face": "glasses",
    "neck": "bowtie",
    "hand": "book",
}


async def _office_agents(client: httpx.AsyncClient, room: UUID) -> dict[str, str]:
    response = await checked(client, "GET", f"/api/rooms/{room}/office-roster", 200)
    return {
        item["id"]: item["displayName"]
        for item in response.json()["participants"]
        if item["kind"] == "agent"
    }


async def _save_outfit(
    client: httpx.AsyncClient,
    room: UUID,
    agent: UUID,
    *,
    shape: str = "mini",
    tint: str = "#6b438b",
) -> None:
    outfit = {**_OUTFIT, "shape": shape, "tint": tint}
    response = await checked(
        client,
        "PUT",
        f"/api/rooms/{room}/agents/{agent}/appearance",
        200,
        json={"expected_version": 0, "appearance": outfit},
    )
    if response.json()["appearance"] != outfit or response.json()["version"] != 1:
        raise AssertionError("The employee's first saved outfit was not restored by the server")


async def _wait_for_work(
    fx: WorkFixture, agent: UUID, label: str, *, author: Role = "requester"
) -> dict[str, str]:
    async with fx.client(author) as requester:
        receipt = await post(requester, fx.room_id, label, recipient_ids=(agent,))
        (assignment,) = receipt["assignmentIds"]
        # The checkpoint reader opens its DB session as the original request author.
        actor = replace(
            fx.identities,
            accounts={**fx.identities.accounts, "requester": fx.identities.accounts[author]},
        )
        await awaited_question(
            replace(fx, identities=actor), UUID(receipt["messageId"]), requester, UUID(assignment)
        )
    return {"assignment": assignment, "message_id": receipt["messageId"], "label": label}


async def seat_fixture(api_base: str, *, performance: bool = False) -> dict:
    """Create independent 0-, 1-, 6- and 8-person rooms with the same real staff identities."""
    fx = await build_fixture(api_base, "timeline", office=True)
    employees = [fx.agent_a, fx.agent_b, fx.agent_c]
    room_ids = {}
    room_agents = {}
    async with fx.client("manager") as manager:
        for index in range(4, 9):
            created = await checked(
                manager,
                "POST",
                "/api/agents",
                201,
                json={
                    "name": f"좌석 검수 {index}",
                    "system_prompt": PROMPT,
                    "model_id": str(fx.identities.model_id),
                    "identity_mode": "per_user",
                },
            )
            agent = UUID(created.json()["id"])
            await give(manager, "agent", str(agent), "user", str(fx.requester_id), "consumer")
            employees.append(agent)
        for count in (0, 1, 6, 8):
            room, _ = await _make_room(manager, fx.requester_id, employees[:count])
            visible = await _office_agents(manager, room)
            if set(visible) != {str(agent) for agent in employees[:count]}:
                raise AssertionError(f"The office roster did not return {count} distinct employees")
            room_ids[str(count)] = str(room)
            room_agents[str(count)] = list(visible)
        overflow = UUID(room_ids["8"])
        names = await _office_agents(manager, overflow)
        custom = employees[::2] if performance else employees[:1]
        looks = (
            ("mini", "#6b438b"),
            ("chubby", "#ed9970"),
            ("tall", "#ac84bd"),
            ("normal", "#77b58a"),
        )
        for agent, (shape, tint) in zip(custom, looks, strict=False):
            await _save_outfit(manager, overflow, agent, shape=shape, tint=tint)
    observer = await room_observer(fx, list(room_ids.values()))
    result = {
        "org_id": str(fx.org_id),
        "tenant_id": str(fx.tenant_id),
        "room_id": str(overflow),
        "room_ids": {
            **room_ids,
            "empty": room_ids["0"],
            "one": room_ids["1"],
            "single": room_ids["1"],
            "six": room_ids["6"],
            "overflow": room_ids["8"],
            "overflow_fallback": room_ids["8"],
        },
        "room_agents": room_agents,
        "room_ids_by_count": room_ids,
        "placements_by_count": room_agents,
        "roster_by_room": {room_ids[count]: ids for count, ids in room_agents.items()},
        "agent_ids": list(names),
        "agent_names": names,
        "custom_agent_ids": [str(agent) for agent in custom],
        "default_agent_ids": [str(agent) for agent in employees if agent not in custom],
        "accounts": {**fx.identities.accounts, "observer": observer},
        "agent_with_appearance": str(employees[0]),
        "agent_with_default": str(employees[1]),
        "expected_saved_appearance": _OUTFIT,
        "scripted_marker": ASK_MARKER,
    }
    if not performance:
        # Pick by the actual room-recipient projection, not the creation or invitation order.
        target = room_agents["8"][-1]
        receipt = await _wait_for_work(
            replace(fx, room_id=overflow),
            UUID(target),
            f"좌석 배정 검수 {ASK_MARKER}",
            author="manager",
        )
        result.update(
            receipt,
            initial_active_agent_id=target,
            initial_waiting_agent_id=target,
            initial_assignment_id=receipt["assignment"],
            initial_assignment_author="manager",
            recipient_id=target,
        )
    return result


async def staff_fixture(api_base: str) -> dict:
    fx = await build_fixture(api_base, "timeline", office=True)
    sibling = await fx.sibling_room()
    async with fx.client("manager") as manager:
        names = await _office_agents(manager, sibling.room_id)
        for agent in (fx.agent_a, fx.agent_c):
            await checked(manager, "DELETE", f"/api/rooms/{fx.room_id}/agents/{agent}", 204)
        for room, expected in ((fx.room_id, {str(fx.agent_b)}), (sibling.room_id, set(names))):
            if set(await _office_agents(manager, room)) != expected:
                raise AssertionError("Removing a room employee changed the wrong roster")
        await _save_outfit(manager, sibling.room_id, fx.agent_a)
    receipt = await _wait_for_work(fx, fx.agent_b, f"오피스 직원 초대·제외 검수 {ASK_MARKER}")
    return {
        **receipt,
        "org_id": str(fx.org_id),
        "tenant_id": str(fx.tenant_id),
        "room_id": str(fx.room_id),
        "sibling_room_id": str(sibling.room_id),
        "accounts": fx.identities.accounts,
        "agent_ids": list(names),
        "agent_names": names,
        "active_agent_id": str(fx.agent_b),
        "saved_candidate_id": str(fx.agent_a),
        "default_candidate_id": str(fx.agent_c),
        "expected_saved_appearance": _OUTFIT,
    }
