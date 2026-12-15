"""Exercise the HTTP reader, opaque page recovery and the final SSE apply boundary."""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse
from starlette.types import Message

from app import database
from app.services import room_timeline_transport
from app.services.room_timeline_audience import TimelineViewer
from app.services.room_timeline_observation import ObservationResponse
from app.services.room_timeline_stream import RoomEventRef, RoomStreamKey
from app.services.room_timeline_stream_queue import RoomOutboundQueue
from app.services.room_timeline_transport import RoomTimelineTransport
from tests.conftest import AuthSession, TestSession, register_session
from tests.rooms.management_api_fixture import member
from tests.rooms.test_room_message_commands import RoomWriter
from tests.rooms.test_room_timeline_messages import _event, _viewer, writer

__all__ = ["member", "writer"]


@pytest.fixture(autouse=True)
def read_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(database, "async_session", TestSession)


async def test_json_routes_recover_scoped_pages_with_no_new_work(
    raw_test_app: FastAPI,
    raw_client: AsyncClient,
    writer: RoomWriter,
    member: AuthSession,
) -> None:
    ids = [(await writer.accept("room_post", text=f"Message {i}"))["messageId"] for i in range(3)]
    path = f"/api/rooms/{writer.room}"
    response = await raw_client.get(f"{path}/snapshot", params={"limit": 1})
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["Cache-Control"]
    state = response.json()
    assert [(m["id"], m["body"]) for m in state["messages"]] == [(ids[-1], "Message 2")]
    assert len(state["participants"]) == 1 and not state["assignments"] and not state["items"]
    assert "avatarRef" not in state["messages"][0]["author"]
    page = await raw_client.get(f"{path}/history", params={"before": state["nextCursor"]})
    assert [m["id"] for m in page.json()["messages"]] == ids[:2]
    for token in (state["cursor"], "x" * 512):
        wrong = await raw_client.get(f"{path}/history", params={"before": token})
        assert wrong.status_code == 409 and "AG_UI_SNAPSHOT_REQUIRED" in wrong.text
    for query in ({}, {"after": state["nextCursor"]}):
        wrong = await raw_client.get(f"{path}/ag-ui", params=query)
        assert wrong.status_code == 409 and "AG_UI_SNAPSHOT_REQUIRED" in wrong.text
    different = await register_session(
        raw_client, email="room-reader-other@example.com", name="Other"
    )
    different.apply(raw_client)
    absent = await raw_client.get(f"{path}/ag-ui", params={"after": state["cursor"]})
    assert absent.status_code == 404 and state["cursor"] not in absent.text
    member.apply(raw_client)
    unknown = await raw_client.get(f"{path}/assignments/{uuid4()}/snapshot")
    assert unknown.status_code == 404
    assert raw_test_app.state.room_timeline_hub.stats().subscribers == 0


async def test_recipient_producer_bounds_lookahead_and_releases_its_db_slot(
    raw_test_app: FastAPI, db: AsyncSession, writer: RoomWriter, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [(await writer.accept("room_post", text=f"Message {i}"))["messageId"] for i in range(5)]
    actor, scope = await _viewer(db, writer)
    key = RoomStreamKey(actor.tenant_id, actor.org_id, scope.room_id)
    viewer = TimelineViewer(actor, scope, int(time.time()) + 60, None)
    events = [await _event(db, ident) for ident in ids]
    refs = [RoomEventRef(e.seq, e.id) for e in events]
    await db.rollback()
    transport: RoomTimelineTransport = raw_test_app.state.room_timeline
    # Exercise the per-recipient path, independent of public fanout optimizations.
    monkeypatch.setattr(transport.public_posts, "try_project", AsyncMock(return_value=None))
    async with transport.hub.subscribe(key, user_id=actor.user_id) as sub:
        with transport.audience.register(sub.member, viewer):
            sub.outbound = RoomOutboundQueue(sub.close, max_entries=2)
            paused = asyncio.Event()
            drain = sub.outbound.wait_empty

            async def observe_drain() -> None:
                if len(sub.outbound):
                    paused.set()
                await drain()

            monkeypatch.setattr(sub.outbound, "wait_empty", observe_drain)
            async with asyncio.timeout(6):
                task = asyncio.create_task(transport._project_batch(sub, refs, actor, scope))
                try:
                    await paused.wait()
                    assert not task.done() and len(sub.outbound) == 2
                    assert transport.hub.stats().active_db_sections == 0
                    groups = [await sub.outbound.get() for _ in refs]
                    await task
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            assert [g.seq for g in groups] == [r.seq for r in refs]
            assert not len(sub.outbound)
            assert not transport.hub.stats().overflows_total


async def test_historical_groups_wait_for_the_preceding_cursor_before_projection(
    raw_test_app: FastAPI,
    db: AsyncSession,
    writer: RoomWriter,
) -> None:
    actor, _ = await _viewer(db, writer)
    await db.rollback()
    transport: RoomTimelineTransport = raw_test_app.state.room_timeline
    expiry = int(time.time()) + 60
    room = UUID(writer.room)
    initial = await transport.snapshot(actor, expiry, room, None, limit=2)
    for body in ("First historical post", "Second historical post"):
        await writer.accept("room_post", text=body)
    reply = await transport.observe(actor, expiry, room, None, after=initial.cursor)
    start = transport.public_posts.recipient_projections
    cursors = []

    async def receive() -> Message:
        await asyncio.Event().wait()
        raise AssertionError("unexpected disconnect")

    async def send(message: Message) -> None:
        if message["type"] != "http.response.body" or not message.get("body"):
            return
        frame = json.loads(message["body"].removeprefix(b"data: "))
        if frame.get("name") == "moldy.room.cursor":
            cursors.append(frame["value"]["cursor"])
            assert transport.public_posts.recipient_projections == start + len(cursors)
            assert transport.hub.stats().queued_outbound == 0
            if len(cursors) == 2:
                raise OSError("both historical groups arrived")

    async with asyncio.timeout(6):
        with pytest.raises(ClientDisconnect):
            await reply({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
    assert len(set(cursors)) == 2
    assert transport.hub.stats().subscribers == 0


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_disconnecting_with_a_half_applied_group_replays_from_original_cursor(
    raw_test_app: FastAPI,
    db: AsyncSession,
    writer: RoomWriter,
) -> None:
    actor, _ = await _viewer(db, writer)
    await db.rollback()
    room = UUID(writer.room)
    transport: RoomTimelineTransport = raw_test_app.state.room_timeline
    expiry = int(time.time()) + 60
    initial = await transport.snapshot(actor, expiry, room, None, limit=2)
    addition = await writer.accept("room_post", text="Replay after a mid-group disconnect")

    async def replay(*, partial: bool) -> list[dict]:
        reply = await transport.observe(actor, expiry, room, None, after=initial.cursor)
        assert isinstance(reply, ObservationResponse)
        received = []

        async def receive() -> Message:
            await asyncio.Event().wait()
            raise AssertionError("unexpected disconnect")

        async def send(message: Message) -> None:
            if message["type"] == "http.response.body" and message.get("body"):
                frame = json.loads(message["body"].removeprefix(b"data: "))
                received.append(frame)
                if (partial and frame["type"] == "TEXT_MESSAGE_CONTENT") or (
                    frame.get("name") == "moldy.room.cursor"
                ):
                    raise OSError("fixture closed the connection")

        async with asyncio.timeout(5):
            with pytest.raises(ClientDisconnect):
                await reply({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
        assert transport.hub.stats().subscribers == 0
        assert transport.hub.stats().active_rooms == 0
        assert transport.hub.stats().active_db_sections == 0
        return received

    half = await replay(partial=True)
    assert half[0]["protocolVersion"] == "1.0"
    assert half[0]["threadId"] == writer.room and half[0]["runId"].startswith("mroom1:subscribe:")
    assert half[-1]["messageId"] == addition["messageId"]
    assert all(frame.get("name") != "moldy.room.cursor" for frame in half)
    complete = await replay(partial=False)
    assert complete[0]["runId"] != half[0]["runId"]
    assert complete[1 : len(half)] == half[1:]
    assert complete[-1]["name"] == "moldy.room.cursor"
    value = complete[-1]["value"]
    assert value["roomId"] == writer.room and value["assignmentId"] is None
    assert value["cursor"] != initial.cursor
    assert (await transport.snapshot(actor, expiry, room, None, limit=5)).messages[0].id == UUID(
        addition["messageId"]
    )


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_idle_client_disconnect_closes_before_next_heartbeat(
    raw_test_app: FastAPI, db: AsyncSession, writer: RoomWriter
) -> None:
    actor, _ = await _viewer(db, writer)
    await db.rollback()
    room = UUID(writer.room)
    transport: RoomTimelineTransport = raw_test_app.state.room_timeline
    expires = int(time.time()) + 60
    snapshot = await transport.snapshot(actor, expires, room, None, limit=1)
    response = await transport.observe(actor, expires, room, None, after=snapshot.cursor)
    started = asyncio.Event()

    async def receive() -> Message:
        await started.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message.get("body") and b"RUN_STARTED" in message["body"]:
            started.set()

    async with asyncio.timeout(1):
        await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
    assert started.is_set()
    assert transport.hub.stats().subscribers == 0
    assert transport.hub.stats().active_rooms == 0


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_office_live_boundary_excludes_replayed_groups_after_each_open(
    raw_test_app: FastAPI, db: AsyncSession, writer: RoomWriter
) -> None:
    actor, _ = await _viewer(db, writer)
    await db.rollback()
    room = UUID(writer.room)
    transport: RoomTimelineTransport = raw_test_app.state.room_timeline
    expires = int(time.time()) + 60
    await writer.accept("room_post", text="Present in the initial snapshot")
    snapshot = await transport.snapshot(actor, expires, room, None, limit=10)

    async def consume(response: StreamingResponse, groups: int) -> list[str]:
        events: list[str] = []
        cursors = 0

        async def receive() -> Message:
            await asyncio.Event().wait()
            raise AssertionError("unexpected disconnect")

        async def send(part: Message) -> None:
            nonlocal cursors
            for line in part.get("body", b"").split(b"\n\n"):
                if not line.startswith(b"data: "):
                    continue
                frame = json.loads(line.removeprefix(b"data: "))
                name = frame.get("name")
                if name == "moldy.room.live":
                    assert frame == {
                        "type": "CUSTOM",
                        "name": name,
                        "value": {"version": 1, "roomId": writer.room, "assignmentId": None},
                    }
                    events.append("live")
                elif name == "moldy.room.message":
                    events.append(frame["value"]["message"]["body"])
                elif name == "moldy.room.cursor":
                    cursors += 1
                    if cursors == groups:
                        raise OSError("all expected groups received")

        async with asyncio.timeout(6):
            with pytest.raises(ClientDisconnect):
                await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
        return events

    first = await transport.observe(
        actor, expires, room, None, after=snapshot.cursor, live_provenance=True
    )
    await writer.accept("room_post", text="First live post")
    assert await consume(first, 1) == ["live", "First live post"]

    await writer.accept("room_post", text="While disconnected")
    resumed = await transport.observe(
        actor, expires, room, None, after=snapshot.cursor, live_provenance=True
    )
    await writer.accept("room_post", text="After reconnect")
    await writer.accept("room_post", text="Still connected")
    assert await consume(resumed, 4) == [
        "First live post",
        "While disconnected",
        "live",
        "After reconnect",
        "Still connected",
    ]
    assert transport.hub.stats().subscribers == 0


async def test_application_headers_preserve_authorization_order_at_the_asgi_send_boundary(
    raw_test_app: FastAPI,
) -> None:
    from fastapi import Request

    first_was_sent = asyncio.Event()
    return_from_send = asyncio.Event()
    authorizations: list[bool] = []
    allowed = True

    @raw_test_app.get("/test-room-read-backpressure")
    async def reader(request: Request) -> StreamingResponse:
        assert request.state.request_id == "timeline-probe"

        async def body() -> AsyncIterator[bytes]:
            yield b"applied cursor"
            authorizations.append(allowed)
            yield b"allowed" if allowed else b"denied"

        return StreamingResponse(body())

    async def receive() -> Message:
        await asyncio.Event().wait()
        raise AssertionError("unexpected disconnect")

    bodies: list[bytes] = []

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            assert dict(message["headers"])[b"x-request-id"] == b"timeline-probe"
        elif content := message.get("body"):
            bodies.append(content)
            if content == b"applied cursor":
                first_was_sent.set()
                await return_from_send.wait()

    scope = {
        "type": "http",
        "asgi": {"spec_version": "2.4"},
        "method": "GET",
        "scheme": "http",
        "path": "/test-room-read-backpressure",
        "query_string": b"",
        "headers": [(b"x-request-id", b"timeline-probe")],
        "http_version": "1.1",
    }
    async with asyncio.timeout(2):
        task = asyncio.create_task(raw_test_app(scope, receive, send))
        try:
            await first_was_sent.wait()
            await asyncio.sleep(0.02)
            allowed = False
        finally:
            return_from_send.set()
            await task
    assert authorizations == [False] and bodies == [b"applied cursor", b"denied"]


async def test_preheader_authority_outage_returns_retry_without_stream_or_cursor(
    raw_test_app: FastAPI, writer: RoomWriter, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.authz.client import AuthzUnavailable

    async def unavailable(*args: object, **kwargs: object) -> None:
        raise AuthzUnavailable("batch_check")

    monkeypatch.setattr("app.services.room_timeline_transport.timeline_scope", unavailable)
    response = await writer.client.get(f"/api/rooms/{writer.room}/ag-ui", params={"after": "old"})
    assert response.status_code == 503 and response.headers["Retry-After"] == "1"
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["error"]["code"] == "AG_UI_READ_UNAVAILABLE"
    assert (
        "old" not in response.text
        and raw_test_app.state.room_timeline_hub.stats().active_rooms == 0
    )


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_live_readers_of_one_plain_post_share_one_signed_source_resolution(
    raw_test_app: FastAPI, db: AsyncSession, writer: RoomWriter
) -> None:
    actor, _ = await _viewer(db, writer)
    await db.rollback()
    room = UUID(writer.room)
    transport: RoomTimelineTransport = raw_test_app.state.room_timeline
    expires = int(time.time()) + 60
    state = await transport.snapshot(actor, expires, room, None, limit=1)
    before_pages = transport.public_posts.verified_pages
    before_projections = transport.public_posts.recipient_projections
    responses = [
        await transport.observe(actor, expires, room, None, after=state.cursor) for _ in range(3)
    ]
    addition = await writer.accept("room_post", text="Three viewers of one signed room post")

    async def consume(response: StreamingResponse) -> tuple[str, str]:
        message = cursor = ""

        async def receive() -> Message:
            await asyncio.Event().wait()
            raise AssertionError("unexpected disconnect")

        async def send(part: Message) -> None:
            nonlocal message, cursor
            if body := part.get("body"):
                frame = json.loads(body.removeprefix(b"data: "))
                if frame.get("name") == "moldy.room.message":
                    message = frame["value"]["message"]["id"]
                if frame.get("name") == "moldy.room.cursor":
                    cursor = frame["value"]["cursor"]
                    raise OSError("reader finished")

        with pytest.raises(ClientDisconnect):
            await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
        return message, cursor

    async with asyncio.timeout(5):
        read = await asyncio.gather(*(consume(response) for response in responses))
    assert {message for message, _ in read} == {addition["messageId"]}
    assert len({cursor for _, cursor in read}) == 3
    assert transport.public_posts.verified_pages - before_pages == 1
    assert transport.public_posts.recipient_projections - before_projections == 3
    assert transport.public_posts.max_batch_readers >= 3
    assert transport.hub.stats().active_db_sections == transport.hub.stats().active_rooms == 0


async def test_history_projects_only_once_with_fresh_permissions_at_original_horizon(
    raw_client: AsyncClient, writer: RoomWriter, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = (await writer.accept("room_post", text="Question"))["messageId"]
    reply = (await writer.accept("room_post", text="Reply", replyToMessageId=root))["messageId"]
    guard = room_timeline_transport.roster_guard_snapshot

    async def concurrent_post(db: AsyncSession) -> None:
        await writer.accept("room_post", text="After the journal horizon")
        await guard(db)

    project = AsyncMock(wraps=room_timeline_transport.snapshot_page)
    monkeypatch.setattr(room_timeline_transport, "roster_guard_snapshot", concurrent_post)
    monkeypatch.setattr(room_timeline_transport, "snapshot_page", project)
    response = await raw_client.get(f"/api/rooms/{writer.room}/history")
    assert response.status_code == 200, response.text
    assert [row["id"] for row in response.json()["messages"]] == [root, reply]
    project.assert_awaited_once()


async def test_history_rejects_changed_access_before_materializing_the_page(
    raw_client: AsyncClient, writer: RoomWriter, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, scope = await _viewer(db, writer)
    await db.rollback()
    changed = replace(scope, visibility_digest="changed")
    monkeypatch.setattr(
        room_timeline_transport, "timeline_scope", AsyncMock(side_effect=[scope, changed])
    )
    project = AsyncMock(wraps=room_timeline_transport.snapshot_page)
    monkeypatch.setattr(room_timeline_transport, "snapshot_page", project)
    response = await raw_client.get(f"/api/rooms/{writer.room}/history")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "AG_UI_SNAPSHOT_REQUIRED"
    project.assert_not_awaited()


async def test_around_walks_both_directions_at_one_authorized_horizon(
    raw_client: AsyncClient, writer: RoomWriter
) -> None:
    ids = [(await writer.accept("room_post", text=f"Room note {i}"))["messageId"] for i in range(7)]
    path = f"/api/rooms/{writer.room}/history"
    around = await raw_client.get(
        path, params={"around": ids[3], "limit": 3, "bidirectional": True}
    )
    assert around.status_code == 200
    page = around.json()
    assert [m["id"] for m in page["messages"]] == ids[2:5]
    legacy = await raw_client.get(path, params={"around": ids[3], "limit": 3})
    assert legacy.status_code == 200 and "afterCursor" not in legacy.json()
    await writer.accept("room_post", text="After the snapshot")
    for key, direction, expected, opposite in (
        ("nextCursor", "before", ids[:2], "afterCursor"),
        ("afterCursor", "after", ids[5:], "nextCursor"),
    ):
        reply = await raw_client.get(
            path, params={direction: page[key], "limit": 3, "bidirectional": True}
        )
        assert reply.status_code == 200, reply.text
        assert [m["id"] for m in reply.json()["messages"]] == expected
        assert opposite in reply.json() and key not in reply.json()
        wrong = "after" if direction == "before" else "before"
        assert (await raw_client.get(path, params={wrong: page[key]})).status_code == 409
    for params in ({"after": page["cursor"]}, {"after": ""}):
        assert (await raw_client.get(path, params=params)).status_code == 409
    assert (await raw_client.get(path, params={"before": "", "after": ""})).status_code == 422
    assert (await raw_client.get(path, params={"around": ids[0], "after": ""})).status_code == 422


async def test_thread_history_excludes_other_threads_and_rejects_reused_positions(
    raw_client: AsyncClient, writer: RoomWriter
) -> None:
    root, other = [
        (await writer.accept("room_post", text=name))["messageId"] for name in ("A", "B")
    ]
    replies = []
    for i in range(4):
        reply = await writer.accept("room_post", text=f"Reply {i}", replyToMessageId=root)
        replies.append(reply["messageId"])
        await writer.accept("room_post", text=f"Elsewhere {i}", replyToMessageId=other)
    path = f"/api/rooms/{writer.room}/history"
    page = (
        await raw_client.get(path, params={"thread": root, "around": replies[1], "limit": 1})
    ).json()
    assert page["threadId"] == root and [m["id"] for m in page["messages"]] == [replies[1]]
    for direction, cursor, ids in (
        ("before", page["nextCursor"], [root, replies[0]]),
        ("after", page["afterCursor"], replies[2:]),
    ):
        read = await raw_client.get(path, params={"thread": root, direction: cursor})
        assert read.status_code == 200, read.text
        assert [m["id"] for m in read.json()["messages"]] == ids
        for target in ({}, {"thread": other}):
            assert (
                await raw_client.get(path, params={**target, direction: cursor})
            ).status_code == 409
    assert (
        await raw_client.get(path, params={"thread": other, "around": replies[0]})
    ).status_code == 404
    assert (await raw_client.get(path, params={"thread": replies[0]})).status_code == 404
    await writer.accept("room_delete", messageId=root, expectedVersion=1)
    withdrawn = await raw_client.get(path, params={"thread": root, "after": page["afterCursor"]})
    assert withdrawn.status_code == 409
    assert replies[1] not in withdrawn.text
    restored = await raw_client.get(path, params={"thread": root, "around": root, "limit": 1})
    assert restored.status_code == 200, restored.text
    [tombstone] = restored.json()["messages"]
    assert tombstone["id"] == root and tombstone["state"] == "deleted"
    assert "body" not in tombstone and tombstone["author"]["kind"] == "anonymous"


async def test_explicit_read_stops_at_page_horizon_and_get_never_marks(
    raw_client: AsyncClient, writer: RoomWriter, member: AuthSession, db: AsyncSession
) -> None:
    from sqlalchemy import select

    from app.models.room_read import RoomReadPosition

    base = f"/api/rooms/{writer.room}"
    await writer.accept("room_post", text="First")
    legacy = await raw_client.get(f"{base}/history")
    assert "readWindow" not in legacy.json()
    response = await raw_client.get(f"{base}/history", params={"read_evidence": True})
    window = response.json()["readWindow"]
    for token, status in ((legacy.json()["cursor"], 200), (window["token"], 409)):
        recheck = await raw_client.get(
            f"{base}/history", params={"read_evidence": True, "viewer_cursor": token}
        )
        assert recheck.status_code == status, recheck.text
    assert window["rows"] == {}
    assert await db.scalar(select(RoomReadPosition.id)) is None
    await writer.accept("room_post", text="After the page")
    for key, status in ((legacy.json()["cursor"], 409), (window["token"], 204)):
        mark = await raw_client.post(
            f"{base}/read", json={"window": key, "markAll": True}, headers=member.headers()
        )
        assert mark.status_code == status, mark.text
    assert await db.scalar(select(RoomReadPosition.last_read_seq)) == 1
