"""Observe direct and group Room membership changes while a different replica commits them."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from app.models.room import RoomMemberPeriod
from room_http import checked, give, revoke
from sqlalchemy import select
from timeline_client import observe, post

if TYPE_CHECKING:
    from pathlib import Path

    import httpx
    from timeline_client import Observation
    from timeline_stack import TimelineStack
    from work_fixtures import WorkFixture


def _require(ok: bool, description: str) -> None:
    if not ok:
        raise AssertionError(description)


async def _period(fixture: WorkFixture) -> UUID:
    async with fixture.db("manager") as db:
        statement = select(RoomMemberPeriod.id).where(
            RoomMemberPeriod.room_id == fixture.room_id,
            RoomMemberPeriod.user_id == fixture.requester_id,
            RoomMemberPeriod.ended_at.is_(None),
        )
        return (await db.scalars(statement)).one()


def _marker(prefix: str) -> str:
    # Keep test identifiers out of phone and national ID detector ranges.
    token = uuid4().hex.translate(str.maketrans("0123456789", "ghijklmnop"))
    return f"{prefix} {token}"


async def _snapshot(client: httpx.AsyncClient, room: UUID) -> dict[str, Any]:
    return (await checked(client, "GET", f"/api/rooms/{room}/snapshot", 200)).json()


async def _applied(stream: Observation, marker: str) -> str:
    await stream.read_until(
        lambda frame: (
            frame.get("name") == "moldy.room.message"
            and frame["value"]["message"].get("body") == marker
        )
    )
    await stream.read_until(lambda frame: frame.get("name") == "moldy.room.cursor")
    if not stream.cursor:
        raise AssertionError("A public message needs a recipient's applied cursor")
    return stream.cursor


async def _public_barrier(writer: httpx.AsyncClient, stream: Observation) -> str:
    marker = _marker("룸 공개 확인")
    await post(writer, stream.room_id, marker)
    return await _applied(stream, marker)


async def _denied_cursor(
    client: httpx.AsyncClient, room: UUID, cursor: str, *, status: int
) -> None:
    async with client.stream("GET", f"/api/rooms/{room}/ag-ui", params={"after": cursor}) as r:
        _require(
            r.status_code == status,
            f"Room access after a membership change returned {r.status_code}",
        )
        if status == 409:
            await r.aread()
            _require(
                r.json()["error"]["code"] == "AG_UI_SNAPSHOT_REQUIRED",
                "Stale period was not rejected",
            )
        _require(
            "json" in r.headers.get("content-type", ""), "Denied cursor returned a Room stream"
        )


async def _watch_close(stream: Observation, *, group: bool) -> str:
    allowed = {"AG_UI_READ_DENIED", "AG_UI_READ_UNAVAILABLE"} if group else {"AG_UI_READ_DENIED"}
    end = "EOF"
    async with asyncio.timeout(15):
        async for frame in stream.frames:
            if end != "EOF" or frame["type"] != "RUN_ERROR" or frame.get("code") not in allowed:
                codes = {"AG_UI_SNAPSHOT_REQUIRED", "AG_UI_READ_DENIED", "AG_UI_READ_UNAVAILABLE"}
                names = {
                    "moldy.room.message",
                    "moldy.room.item",
                    "moldy.room.cursor",
                    "moldy.room.assignment",
                    "moldy.room.invalidate",
                }
                kinds = {"CUSTOM", "RUN_STARTED", "RUN_ERROR", "RUN_FINISHED", "ACTIVITY_SNAPSHOT"}
                kind = frame.get("type") if frame.get("type") in kinds else "other"
                name = frame.get("name") if frame.get("name") in names else "other"
                code = frame.get("code") if frame.get("code") in codes else "other"
                raise AssertionError(
                    f"Revoked {'group' if group else 'direct'} replay received {kind}/{name}/{code}"
                )
            _require(
                frame.keys() <= {"type", "code", "message", "timestamp"}
                and frame.get("message") == "Room observation ended.",
                "Access loss must carry a generic error with no private data",
            )
            stream.received.append(frame)
            end = frame["code"]
    return end


async def _lost_period(
    fixture: WorkFixture,
    survivor: WorkFixture,
    stack: TimelineStack,
    writer: httpx.AsyncClient,
    reader: httpx.AsyncClient,
    remove: Callable[[], Awaitable[None]],
    recover: Callable[[], Awaitable[object]],
    *,
    group: bool,
) -> dict:
    """Keep two subscriptions active. Only the revoked period may stop receiving Room data."""
    room = fixture.room_id
    tag = str(uuid4())
    old_period = await _period(fixture)
    first = await _snapshot(reader, room)
    other = await _snapshot(reader, survivor.room_id)
    observations = stack.observations
    if observations is None:
        raise AssertionError("Membership checks need per-reader send observations")
    applied_marker = _marker("첫 재생 글")
    await post(writer, room, applied_marker)
    await post(writer, room, _marker("다음 재생 글"))
    async with AsyncExitStack() as streams:
        retained = await streams.enter_async_context(
            observe(reader, survivor.room_id, after=other["cursor"])
        )
        await _public_barrier(writer, retained)
        async with observations.pause_after_replay_cursor(0, tag):
            affected = await streams.enter_async_context(
                observe(reader, room, after=first["cursor"], tag=tag)
            )
            old_cursor = await _applied(affected, applied_marker)
            await observations.wait_blocked(0, tag)
            # One actual replay group reached the socket. Revoke before the product
            # can evaluate the next group's send permission on the other replica.
            await remove()
        async with asyncio.TaskGroup() as tasks:
            terminal = tasks.create_task(_watch_close(affected, group=group))
            # A returning member may read this public post from a fresh snapshot under R23.
            unseen = _marker("부재 중 공개 글")
            await post(writer, room, unseen)
            await _public_barrier(writer, retained)

        committed_at = await observations.revocation_time(room, old_period)
        authorizations = observations.frame_authorizations(0, tag, committed_at)
        _require(
            authorizations["allowed_before"] > 0 and authorizations["allowed_started_after"] == 0,
            "A fresh send permission was granted after the other replica revoked the member",
        )
        _require(
            observations.sent_data_after(0, tag, committed_at) == 0,
            "The first replica sent Room data after the other replica revoked the member",
        )
        await checked(reader, "GET", f"/api/rooms/{room}/snapshot", 404)
        await _denied_cursor(reader, room, old_cursor, status=404)
        await recover()
        _require(await _period(fixture) != old_period, "Restored access must open a new period")
        await _denied_cursor(reader, room, old_cursor, status=409)
        fresh = await _snapshot(reader, room)
        _require(
            sum(item.get("body") == unseen for item in fresh["messages"]) == 1,
            "Restored membership did not recover the public post committed during absence",
        )
        async with observe(reader, room, after=fresh["cursor"]) as rejoined:
            await _public_barrier(writer, rejoined)
            verified = await stack.verify_transcripts(
                [affected.received, retained.received, rejoined.received]
            )
    return {
        "verified_sdk_observations": verified,
        "terminal": terminal.result(),
        "replay_groups_applied_before_revocation": 1,
        "post_revocation_data_frames": 0,
        "frame_authorizations": authorizations,
        "sibling_observation_continued": True,
        "stale_period_cursor_status": 409,
        "absent_public_post_recovered": True,
    }


async def _change_group(manager: httpx.AsyncClient, path: str, user: UUID, *, join: bool) -> None:
    group = await checked(manager, "GET", path, 200)
    headers = {"If-Match": group.headers["etag"]}
    if join:
        await checked(
            manager, "POST", f"{path}/members", 201, headers=headers, json={"user_id": str(user)}
        )
    else:
        await checked(manager, "DELETE", f"{path}/members/{user}", 204, headers=headers)


async def verify(fixture: WorkFixture, stack: TimelineStack, output: Path) -> dict:
    target = await fixture.sibling_room()
    survivor = await fixture.sibling_room()
    async with (
        replace(target, api_base=stack.api_bases[1]).client("manager") as manager,
        target.client("requester") as member,
    ):
        group_path = f"/api/orgs/{fixture.org_id}"
        org = await checked(manager, "GET", group_path, 200)
        group = await checked(
            manager,
            "POST",
            f"{group_path}/groups",
            201,
            headers={"If-Match": org.headers["etag"]},
            json={"name": _marker("룸 검수")},
        )
        gid = group.json()["id"]
        group_path = f"{group_path}/groups/{gid}"
        direct_grant = target.room_grant_id

        async def restore_direct() -> None:
            nonlocal direct_grant
            direct_grant = await give(
                manager, "room", str(target.room_id), "user", str(target.requester_id), "member"
            )

        direct = await _lost_period(
            target,
            survivor,
            stack,
            manager,
            member,
            lambda: revoke(manager, direct_grant),
            restore_direct,
            group=False,
        )
        await give(manager, "room", str(target.room_id), "group", gid, "member")
        await _change_group(manager, group_path, target.requester_id, join=True)
        active_period = await _period(target)
        snapshot = await _snapshot(member, target.room_id)
        async with observe(member, target.room_id, after=snapshot["cursor"]) as continuous:
            await _public_barrier(manager, continuous)
            await revoke(manager, direct_grant)
            await _public_barrier(manager, continuous)
            await stack.verify_transcripts([continuous.received])
        _require(
            await _period(target) == active_period, "The remaining group grant lost its period"
        )
        group_report = await _lost_period(
            target,
            survivor,
            stack,
            manager,
            member,
            lambda: _change_group(manager, group_path, target.requester_id, join=False),
            lambda: _change_group(manager, group_path, target.requester_id, join=True),
            group=True,
        )
    return {
        "direct": direct,
        "group": group_report,
        "unbroken_group_period": True,
    }
