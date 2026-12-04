"""Stage 3-1 acceptance on the product API, real OpenFGA and isolated PostgreSQL."""

# ruff: noqa: S101 -- assertions are the acceptance criteria for this test.

import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import httpx
import psycopg
from room_fixtures import prepare_fixtures, set_room_feature
from room_http import checked, give, list_rooms, login, revoke, roster, select_org
from room_periods_check import verify_periods


async def make_room(client: httpx.AsyncClient, *, body: dict[str, str] | None = None) -> str:
    if body is None:
        body = {"request_id": str(uuid4())}
    room = (await checked(client, "POST", "/api/rooms", 201, json=body)).json()
    first = (await checked(client, "GET", f"/api/rooms/{room['id']}", 200)).json()
    assert first["id"] == room["id"]
    assert "can_view" in first["permissions"]
    assert room["projection_status"] == "confirmed"
    assert room["name"] is None
    assert room["response_mode"] == "mention_only"
    assert "can_view" in room["permissions"]
    assert "can_edit_room" in room["permissions"]
    return room["id"]


def seed_display(db: psycopg.Connection, room_id: str, name: str, *, older: bool = False) -> None:
    # Human-authored metadata is closed to the product until stage 3-3. Only these
    # deterministic titles are seeded, after the real create path projects ownership.
    with db.cursor() as cursor:
        cursor.execute(
            "UPDATE rooms SET name = %s, last_activity_at = last_activity_at - "
            "(%s * interval '1 day') WHERE id = %s",
            (name, int(older), room_id),
        )
        assert cursor.rowcount == 1


async def current_fga(
    client: httpx.AsyncClient, env: dict[str, str], actor: str, resource: str, relation: str
) -> bool:
    response = await checked(
        client,
        "POST",
        f"/stores/{env['OPENFGA_STORE_ID']}/check",
        200,
        json={
            "authorization_model_id": env["OPENFGA_MODEL_ID"],
            "tuple_key": {"user": f"user:{actor}", "relation": relation, "object": resource},
            "consistency": "HIGHER_CONSISTENCY",
            "context": {"current_time": datetime.now(UTC).isoformat()},
        },
    )
    decision = response.json()["allowed"]
    assert isinstance(decision, bool)
    return decision


async def agent_bindings(
    owner: httpx.AsyncClient, room_a: str, room_b: str, agent_ids: dict[str, str]
) -> None:
    candidates = (await checked(owner, "GET", f"/api/rooms/{room_a}/agent-candidates", 200)).json()
    assert set(agent_ids.values()) <= {item["agent_id"] for item in candidates["items"]}
    for room_id, role in ((room_a, "researcher"), (room_b, "writer")):
        path = f"/api/rooms/{room_id}/agents"
        for agent_id in agent_ids.values():
            body = {"agent_id": agent_id, "role": role}
            row = (await checked(owner, "POST", path, 201, json=body)).json()
            assert row["agent_id"] == agent_id
            assert row["role"] == role
            same = (await checked(owner, "POST", path, 200, json=body)).json()
            assert same == row
            await checked(owner, "POST", path, 409, json={**body, "role": "member"})
    fixed = agent_ids["fixed"]
    changed = await checked(
        owner, "PATCH", f"/api/rooms/{room_a}/agents/{fixed}", 200, json={"role": "reviewer"}
    )
    assert changed.json()["role"] == "reviewer"
    agents = {a["agent_id"]: a["role"] for a in (await roster(owner, room_a))["agents"]}
    assert agents == {fixed: "reviewer", agent_ids["per_user"]: "researcher"}
    expected_in_b = dict.fromkeys(agent_ids.values(), "writer")
    assert {
        a["agent_id"]: a["role"] for a in (await roster(owner, room_b))["agents"]
    } == expected_in_b
    await checked(owner, "DELETE", f"/api/rooms/{room_a}/agents/{fixed}", 204)
    assert fixed not in {a["agent_id"] for a in (await roster(owner, room_a))["agents"]}
    assert {
        a["agent_id"]: a["role"] for a in (await roster(owner, room_b))["agents"]
    } == expected_in_b
    await checked(
        owner,
        "POST",
        f"/api/rooms/{room_a}/agents",
        201,
        json={"agent_id": fixed, "role": "reviewer"},
    )


async def lifecycle(owner: httpx.AsyncClient) -> str:
    await checked(owner, "POST", "/api/rooms", 422, json={"name": "합성 입력"})
    room_id = await make_room(owner, body={})
    path = f"/api/rooms/{room_id}"
    await checked(owner, "PATCH", path, 422, json={"purpose": "합성 입력"})
    updated = (await checked(owner, "PATCH", path, 200, json={"response_mode": "suggest"})).json()
    assert updated["response_mode"] == "suggest"
    assert (await checked(owner, "POST", path + "/archive", 200)).json()["archived_at"]
    assert room_id not in {r["id"] for r in await list_rooms(owner)}
    assert room_id in {r["id"] for r in await list_rooms(owner, archived="true")}
    await checked(owner, "PATCH", path, 409, json={"response_mode": "mention_only"})
    assert (await checked(owner, "POST", path + "/restore", 200)).json()["archived_at"] is None
    assert room_id in {r["id"] for r in await list_rooms(owner)}
    await checked(owner, "DELETE", path, 204)
    await checked(owner, "GET", path, 404)
    assert room_id not in {r["id"] for r in await list_rooms(owner)}
    return room_id


async def retired_agent_snapshot(
    owner: httpx.AsyncClient, room_a: str, room_b: str, agent: str
) -> None:
    """Retire the real agent through its owner and follow its two room memberships."""
    before = {}
    for room in (room_a, room_b):
        rows = (await roster(owner, room))["agents"]
        [row] = [item for item in rows if item["agent_id"] == agent]
        assert row["availability"] == "available"
        assert row["display_name"]
        before[room] = row
    await checked(owner, "DELETE", f"/api/agents/{agent}", 204)
    for room in (room_a, room_b):
        rows = (await roster(owner, room))["agents"]
        [row] = [item for item in rows if item["agent_id"] == agent]
        assert row == {**before[room], "availability": "unavailable"}
    await checked(
        owner, "PATCH", f"/api/rooms/{room_a}/agents/{agent}", 409, json={"role": "member"}
    )
    await checked(owner, "DELETE", f"/api/rooms/{room_a}/agents/{agent}", 204)
    assert agent not in {item["agent_id"] for item in (await roster(owner, room_a))["agents"]}
    assert agent in {item["agent_id"] for item in (await roster(owner, room_b))["agents"]}


def audit_actions(db: psycopg.Connection, state: dict, lifecycle_room: str) -> list[str]:
    with db.cursor() as cursor:
        cursor.execute(
            "SELECT action, outcome, actor_user_id, tenant_id, org_id, metadata "
            "FROM audit_events WHERE target_type = 'room' AND target_id = %s "
            "AND action IN ('room.create', 'room.update', 'room.archive', "
            "'room.restore', 'room.delete')",
            (lifecycle_room,),
        )
        events = cursor.fetchall()
    expected = {"room.create", "room.update", "room.archive", "room.restore", "room.delete"}
    assert {e[0] for e in events} == expected, "Missing room lifecycle audit"
    for action, outcome, actor, tenant, org, metadata in events:
        assert outcome == "success"
        assert str(actor) == state["owner"]["id"]
        assert str(tenant) == state["tenant_id"]
        assert str(org) == state["org_id"]
        if action == "room.update":
            assert metadata == {"response_mode": "suggest"}
        else:
            assert not metadata
    return sorted(expected)


async def govern_without_content(
    governor: httpx.AsyncClient, member: httpx.AsyncClient, state: dict
) -> dict:
    body = {"request_id": str(uuid4())}
    room = await make_room(member, body=body)
    replay = (await checked(member, "POST", "/api/rooms", 200, json=body)).json()
    assert replay["id"] == room
    assert replay["projection_status"] == "confirmed"
    assert "can_view" in replay["permissions"]
    path = f"/api/rooms/{room}"
    transfer = f"/api/resources/room/{room}/transfer"
    for caller, previous, successor in (
        (member, "member", "owner"),
        (governor, "owner", "member"),
    ):
        body = {"new_owner_id": state[successor]["id"], "keep_manager": False}
        moved = (await checked(caller, "POST", transfer, 200, json=body)).json()
        assert moved["resource_id"] == room
        assert moved["previous_owner_id"] == state[previous]["id"]
        assert moved["owner_id"] == state[successor]["id"]
        assert moved["manager_grant_id"] is None
        await checked(caller, "GET", path, 404)
    assert (await checked(member, "GET", path, 200)).json()["owner_user_id"] == state["member"][
        "id"
    ]
    assert room not in {item["id"] for item in await list_rooms(governor)}
    await checked(governor, "GET", path, 404)
    await checked(governor, "GET", path + "/participants", 404)
    card = (await checked(governor, "GET", path + "/governance", 200)).json()
    assert set(card) == {"id", "archived_at", "permissions"}
    assert card["id"] == room
    assert set(card["permissions"]) == {"can_govern", "can_delete", "can_archive", "can_revoke"}
    assert (await checked(governor, "POST", path + "/archive", 200)).json()["archived_at"]
    assert room in {item["id"] for item in await list_rooms(member, archived="true")}
    assert (await checked(governor, "POST", path + "/restore", 200)).json()["archived_at"] is None
    await checked(governor, "DELETE", path, 204)
    await checked(member, "GET", path, 404)
    return {
        "ownership_transfers": 2,
        "content_hidden": True,
        "lifecycle": ["archive", "restore", "delete"],
    }


async def feature_drain(
    owner: httpx.AsyncClient, member: httpx.AsyncClient, state: dict, mode: str
) -> dict:
    shared = {room["id"] for room in state["rooms"].values()}
    scratch = await make_room(owner)
    personal = await make_room(member)
    member_grant = None
    if mode == "enforce":
        member_grant = await give(owner, "room", scratch, "user", state["member"]["id"], "member")
        await checked(member, "GET", f"/api/rooms/{scratch}", 200)

    await set_room_feature(owner, state, False)
    for client, readable, denied in (
        (owner, shared | {scratch}, {personal}),
        (
            member,
            shared | {scratch, personal} if member_grant else {personal},
            set() if member_grant else shared | {scratch},
        ),
    ):
        visible = {room["id"] for room in await list_rooms(client)}
        assert readable <= visible
        assert visible.isdisjoint(denied)
        for room in readable:
            detail = (await checked(client, "GET", f"/api/rooms/{room}", 200)).json()
            assert detail["id"] == room
            assert "can_view" in detail["permissions"]
        for room in denied:
            await checked(client, "GET", f"/api/rooms/{room}", 404)
        create = await checked(client, "POST", "/api/rooms", 403, json={})
        assert create.json()["error"]["code"] == "ROOM_READ_ONLY"
    for client, own_room in ((owner, scratch), (member, personal)):
        edit = await checked(
            client, "PATCH", f"/api/rooms/{own_room}", 403, json={"response_mode": "suggest"}
        )
        assert edit.json()["error"]["code"] == "ROOM_READ_ONLY"
        assert (await checked(client, "GET", f"/api/rooms/{own_room}", 200)).json()[
            "response_mode"
        ] == "mention_only"
    if member_grant:
        refused = await checked(
            owner,
            "POST",
            f"/api/resources/room/{scratch}/grants",
            403,
            json={"level": "member", "principal": {"type": "group", "id": state["group_id"]}},
        )
        assert refused.json()["error"]["code"] == "ROOM_READ_ONLY"
        await revoke(owner, member_grant)
        await checked(member, "GET", f"/api/rooms/{scratch}", 404)
        visible = {room["id"] for room in await list_rooms(member)}
        assert scratch not in visible
        assert shared <= visible
    await set_room_feature(owner, state, True)
    for client, own_room in ((owner, scratch), (member, personal)):
        edit = (
            await checked(
                client, "PATCH", f"/api/rooms/{own_room}", 200, json={"response_mode": "suggest"}
            )
        ).json()
        assert edit["response_mode"] == "suggest"
        await checked(client, "DELETE", f"/api/rooms/{own_room}", 204)
    return {
        "disabled_reads": 200,
        "disabled_creation": 403,
        "disabled_settings": 403,
        "member_grant_revoked_while_disabled": bool(member_grant),
        "enabled_settings": 200,
    }


def check_agent_audit(
    db: psycopg.Connection, room: str, org: str, state: dict, agents: dict
) -> None:
    events = db.execute(
        "SELECT action, metadata, actor_user_id, outcome, tenant_id, org_id FROM audit_events "
        "WHERE target_type='room' AND target_id=%s AND action LIKE 'room.agent_%%' "
        "ORDER BY created_at, id",
        (room,),
    ).fetchall()
    fixed, per_user = agents["fixed"], agents["per_user"]
    assert [(action, data) for action, data, *_ in events] == [
        ("room.agent_invite", {"agent_id": fixed, "role": "researcher"}),
        ("room.agent_invite", {"agent_id": per_user, "role": "researcher"}),
        ("room.agent_role_change", {"agent_id": fixed, "role": "reviewer"}),
        ("room.agent_remove", {"agent_id": fixed}),
        ("room.agent_invite", {"agent_id": fixed, "role": "reviewer"}),
    ]
    for _, _, actor, outcome, tenant, organization in events:
        assert str(actor) == state["owner"]["id"]
        assert outcome == "success"
        assert str(tenant) == state["tenant_id"]
        assert str(organization) == org


async def first_grant_visibility(
    member: httpx.AsyncClient,
    db: psycopg.Connection,
    fga: httpx.AsyncClient,
    env: dict[str, str],
    room: str,
    user: str,
    grant: str,
) -> None:
    received = {row["id"] for row in await list_rooms(member)}
    if received == {room}:
        return
    # Preserve the first response. Read diagnostics after it without retrying the assertion.
    snapshot = db.execute(
        """SELECT clock_timestamp(), r.membership_check_at,
                  (SELECT state FROM resource_grants WHERE id=%s),
                  (SELECT count(*) FROM room_member_periods p WHERE p.room_id=r.id
                   AND p.user_id=%s AND p.ended_at IS NULL AND p.confirmed_sources IS NOT NULL)
           FROM rooms r WHERE r.id=%s""",
        (grant, user, room),
    ).fetchone()
    projection = db.execute(
        """SELECT seq, op, attempts, created_at, next_attempt_at, processed_at,
                  last_error IS NOT NULL FROM authz_outbox
           WHERE tuple_key=%s ORDER BY seq DESC LIMIT 1""",
        (f"user:{user} member room:{room}",),
    ).fetchone()
    authority = {
        permission: await current_fga(fga, env, user, f"room:{room}", permission)
        for permission in ("member", "can_view")
    }
    raise AssertionError(
        f"First shared-room list returned {len(received)} rows, expected only the new room. "
        f"Database [time, due, grant state, confirmed periods]={snapshot}, OpenFGA={authority}, "
        f"outbox [seq, op, failures, created, next attempt, processed, has error]={projection}"
    )


async def scope_matrix(
    owner: httpx.AsyncClient,
    member: httpx.AsyncClient,
    fga: httpx.AsyncClient,
    db: psycopg.Connection,
    state: dict,
    env: dict[str, str],
    mode: str,
) -> tuple[list[dict], dict[str, dict]]:
    rows = []
    rooms: dict[str, dict] = {}
    other_room: str | None = None
    for scope, prefix in (("primary", ""), ("other", "other_")):
        org = state[prefix + "org_id"]
        await select_org(owner, org)
        await select_org(member, org)
        room_a, room_b = await make_room(owner), await make_room(owner)
        title_a, title_b = (
            ("검수 룸 A", "검수 룸 B") if not prefix else ("다른 조직 A", "다른 조직 B")
        )
        seed_display(db, room_a, title_a)
        seed_display(db, room_b, title_b)
        if scope == "primary":
            rooms = {"a": {"id": room_a, "name": title_a}, "b": {"id": room_b, "name": title_b}}
        else:
            other_room = room_a
            for client in (owner, member):
                await checked(client, "GET", "/api/rooms/" + rooms["a"]["id"], 404)
        assert {r["id"] for r in await list_rooms(owner)} == {room_a, room_b}
        for room_id, title in ((room_a, title_a), (room_b, title_b)):
            assert [r["id"] for r in await list_rooms(owner, search=title)] == [room_id]
            detail = (await checked(owner, "GET", f"/api/rooms/{room_id}", 200)).json()
            assert detail["name"] == title
            assert not await list_rooms(member, search=title)
            await checked(member, "GET", f"/api/rooms/{room_id}", 404)
        assert not await list_rooms(member)
        agents = {key: state[prefix + key + "_agent_id"] for key in ("fixed", "per_user")}
        with db.cursor() as cursor:
            for identity, identifier in agents.items():
                cursor.execute("SELECT identity_mode FROM agents WHERE id=%s", (identifier,))
                assert cursor.fetchone() == (identity,)
        await agent_bindings(owner, room_a, room_b, agents)
        check_agent_audit(db, room_a, org, state, agents)
        if mode == "enforce":
            trial = await give(owner, "room", room_b, "user", state["member"]["id"], "member")
            await first_grant_visibility(member, db, fga, env, room_b, state["member"]["id"], trial)
            assert [r["id"] for r in await list_rooms(member, search=title_b)] == [room_b]
            assert not await list_rooms(member, search=title_a)
            assert (await checked(member, "GET", f"/api/rooms/{room_b}", 200)).json()[
                "id"
            ] == room_b
            assert await current_fga(fga, env, state["member"]["id"], f"room:{room_b}", "can_view")
            await checked(
                member, "PATCH", f"/api/rooms/{room_b}", 403, json={"response_mode": "suggest"}
            )
            await checked(
                member,
                "POST",
                f"/api/rooms/{room_b}/agents",
                403,
                json={"agent_id": agents["fixed"], "role": "reviewer"},
            )
            await checked(member, "GET", f"/api/rooms/{room_a}", 404)
        else:
            refused = await checked(
                owner,
                "POST",
                f"/api/resources/room/{room_b}/grants",
                403,
                json={
                    "principal": {"type": "user", "id": state["member"]["id"]},
                    "level": "member",
                },
            )
            assert refused.json()["error"]["code"] == "ROOM_SHARING_UNAVAILABLE"
            trial = None
        for identity, identifier in agents.items():
            if mode == "enforce":
                for relation in ("consumer", "can_run"):
                    assert not await current_fga(
                        fga, env, state["member"]["id"], f"agent:{identifier}", relation
                    ), "Room membership unexpectedly granted agent execution"
                assert await current_fga(
                    fga, env, state["owner"]["id"], f"agent:{identifier}", "can_run"
                )
                explicit = await give(
                    owner, "agent", identifier, "user", state["member"]["id"], "consumer"
                )
                assert await current_fga(
                    fga, env, state["member"]["id"], f"agent:{identifier}", "can_run"
                )
                await revoke(owner, explicit)
                assert not await current_fga(
                    fga, env, state["member"]["id"], f"agent:{identifier}", "can_run"
                )
            rows.append(
                {
                    "mode": mode,
                    "organization": scope,
                    "agent_identity": identity,
                    "owner_room_count": 2,
                    "member_room_count_before_grant": 0,
                    "member_room_count_after_grant_attempt": 1 if mode == "enforce" else 0,
                }
            )
        if trial:
            await revoke(owner, trial)
            await checked(member, "GET", f"/api/rooms/{room_b}", 404)
        assert not await list_rooms(member)
        if scope == "other":
            await retired_agent_snapshot(owner, room_a, room_b, agents["fixed"])
    await select_org(owner, state["org_id"])
    await select_org(member, state["org_id"])
    assert other_room is not None
    for client in (owner, member):
        await checked(client, "GET", f"/api/rooms/{other_room}", 404)
    return rows, rooms


async def run_matrix(
    mode: str, api_url: str, owner_dsn: str, fga_env: dict[str, str]
) -> tuple[dict, dict]:
    if mode not in {"legacy", "shadow", "enforce"} or fga_env.get("AUTHZ_MODE") != mode:
        raise ValueError("Expected one configured Rooms acceptance mode")
    if urlparse(api_url).hostname not in {"127.0.0.1", "localhost"} or urlparse(
        fga_env["OPENFGA_API_URL"]
    ).hostname not in {"127.0.0.1", "localhost"}:
        raise ValueError("Use the private local API and OpenFGA")
    if not urlparse(owner_dsn).path.startswith("/moldy_e2e_scripted_agui_"):
        raise ValueError("Use the disposable acceptance database")
    state = await asyncio.to_thread(prepare_fixtures, owner_dsn, fga_env, api_url)
    checks: dict = {}
    async with (
        httpx.AsyncClient(base_url=api_url, trust_env=False, timeout=20) as owner,
        httpx.AsyncClient(base_url=api_url, trust_env=False, timeout=20) as member,
        httpx.AsyncClient(
            base_url=fga_env["OPENFGA_API_URL"],
            trust_env=False,
            timeout=5,
            headers={"Authorization": "Bearer " + fga_env["OPENFGA_API_TOKEN"]},
        ) as fga,
    ):
        await login(owner, state["owner"], state["org_id"])
        await login(member, state["member"], state["org_id"])
        with psycopg.connect(owner_dsn, autocommit=True) as db:
            checks["matrix"], state["rooms"] = await scope_matrix(
                owner, member, fga, db, state, fga_env, mode
            )
            scratch = await lifecycle(owner)
            checks["lifecycle_audit"] = audit_actions(db, state, scratch)
            if mode == "enforce":
                checks["governance"] = await govern_without_content(owner, member, state)
                direct, checks["membership_periods"] = await verify_periods(
                    owner, member, db, state, state["rooms"]["a"]["id"], state["rooms"]["b"]["id"]
                )
                state["member_a_grant_id"] = direct
                for n in range(48):
                    room_id = await make_room(owner)
                    seed_display(db, room_id, f"목록 검수 {n + 1:02}", older=True)
                page = (await checked(owner, "GET", "/api/rooms", 200, params={"limit": 50})).json()
                assert len({r["id"] for r in page["items"]}) == 50
                assert not page["has_more"]
                assert {r["id"] for r in await list_rooms(member)} == {
                    r["id"] for r in state["rooms"].values()
                }
                state["list_count"] = 50
                checks["named_rooms"] = 50
            checks["feature_drain"] = await feature_drain(owner, member, state, mode)
    return checks, state


if __name__ == "__main__":
    report, fixture = asyncio.run(
        run_matrix(
            os.environ["AUTHZ_MODE"],
            os.environ["NEXT_PUBLIC_API_BASE_URL"],
            os.environ["ROOMS_FIXTURE_ADMIN_URL"],
            dict(os.environ),
        )
    )
    for destination, payload in zip(sys.argv[1:], (report, fixture), strict=True):
        path = Path(destination)
        if path.parent.stat().st_mode & 0o077:
            raise ValueError("Matrix output requires a private directory")
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
