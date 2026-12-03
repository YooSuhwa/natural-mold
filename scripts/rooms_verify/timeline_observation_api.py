"""Uvicorn factory for SQL metrics and one-reader transport faults in a local timeline test."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from app import database
from app.jobs import wake
from app.main import app as product_app
from pool_observation import observe_queue
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from timeline_chat_admission_timings import ChatAdmissionTimings
from timeline_observation import local_app_dsn, marker, sent_data_count

_JOURNAL = re.compile(r'\b(?:from|join)\s+(?:"?public"?\.)?"?room_events"?\b', re.I)
_READ = re.compile(r"^\s*(?:/\*.*?\*/\s*)*(?:select|with)\b", re.I | re.S)
_probe: ContextVar[str | None] = ContextVar("room_probe", default=None)
_sender: ContextVar[asyncio.Task[Any] | None] = ContextVar("room_sender", default=None)


class ReplicaObserver:
    def __init__(self, directory: Path, index: int) -> None:
        self.directory = directory
        self.index = index
        self.chat_timings = (
            ChatAdmissionTimings()
            if os.getenv("ROOMS_TEST_CHAT_ADMISSION_TIMINGS") == "1"
            else None
        )
        self.started = time.monotonic_ns()
        self.file = directory / f"replica-{index}-{os.getpid()}.json"
        self.sql_calls = self.selects = self.journal = self.timeouts = 0
        self.pool_retrievals = self.pool_blocked = self.pool_wait_ns = 0
        self.listener_pid: int | None = None
        self.max_sections = self.max_checked_out = 0
        self.hub: Any = None
        self.snapshotter: asyncio.Task[None] | None = None
        self.pool: Any = database.engine.sync_engine.pool

    def install(self) -> None:
        if self.chat_timings is not None:
            self.chat_timings.install()

        def statement(
            connection: Any,
            _cursor: Any,
            sql: str,
            _parameters: Any,
            context: Any,
            _many: bool,
        ) -> None:
            if connection.engine.url.database != database.engine.url.database:
                return
            self.sql_calls += 1
            compiled = getattr(context, "compiled", None)
            if getattr(getattr(compiled, "statement", None), "is_select", False) or _READ.match(
                sql
            ):
                self.selects += 1
                if _JOURNAL.search(sql):
                    self.journal += 1

        def detached(adapted: Any, _record: Any) -> None:
            task = asyncio.current_task()
            if task is not None and task.get_name() == "wake-listener":
                self.listener_pid = adapted.driver_connection.get_server_pid()

        def checked_out(_connection: Any, _record: Any, _proxy: Any) -> None:
            self.max_checked_out = max(self.max_checked_out, self.pool.checkedout())

        def queue_wait(_ended: int, waited_ns: int, _expired: int) -> None:
            self.pool_retrievals += 1
            if waited_ns:
                self.pool_blocked += 1
                self.pool_wait_ns += waited_ns

        if os.getenv("ROOMS_TEST_PG_PID"):
            observe_queue(self.pool, queue_wait)
        event.listen(self.pool, "checkout", checked_out)
        event.listen(Engine, "before_cursor_execute", statement)
        event.listen(self.pool, "detach", detached)
        get = self.pool._do_get  # noqa: SLF001 -- count only real QueuePool checkout failures.

        def get_slot() -> Any:
            try:
                return get()
            except PoolTimeout:
                self.timeouts += 1
                raise

        self.pool._do_get = get_slot  # noqa: SLF001

    def install_result_hold(self) -> None:
        from app.authz.org_context import OrgContext
        from app.services import room_result_recovery

        recover = room_result_recovery.recover_room_result

        async def scheduled(actor: OrgContext, run_id: UUID) -> UUID | None:
            path = self.directory / f"pause-result-{actor.user_id}"
            if path.is_file():
                waiting = self.directory / f"held-result-{actor.user_id}-{uuid4()}"
                waiting.touch(mode=0o600)
                try:
                    limit = time.monotonic() + 45
                    while path.is_file() and time.monotonic() < limit:  # noqa: ASYNC110
                        await asyncio.sleep(0.05)
                finally:
                    waiting.unlink(missing_ok=True)
            return await recover(actor, run_id)

        room_result_recovery.recover_room_result = scheduled

    def install_authorization_observer(self) -> None:
        from app.services.room_timeline_audience import RoomTimelineAudience
        from app.services.room_timeline_observation import ObservationResponse
        from app.services.room_timeline_stream import RoomStreamKey, RoomStreamMember

        stream_response = ObservationResponse.stream_response
        authorize = RoomTimelineAudience.for_frame
        directory, index = self.directory, self.index

        async def stream(self: ObservationResponse, send: Send) -> None:
            token = _sender.set(asyncio.current_task())
            try:
                await stream_response(self, send)
            finally:
                _sender.reset(token)

        async def authorized(
            self: RoomTimelineAudience, key: RoomStreamKey, member: RoomStreamMember
        ) -> str | None:
            tag = _probe.get()
            # The producer also invokes for_frame before projection. Only the actual
            # stream task's decision immediately before a frame yield belongs here.
            if tag is None or _sender.get() is not asyncio.current_task():
                return await authorize(self, key, member)
            started = time.monotonic_ns()
            permitted = -1
            try:
                result = await authorize(self, key, member)
                permitted = int(result is None)
                return result
            finally:
                finished = time.monotonic_ns()
                with marker(directory, index, tag, "checks").open("a", encoding="ascii") as out:
                    out.write(f"{started} {finished} {permitted}\n")

        ObservationResponse.stream_response = stream
        RoomTimelineAudience.for_frame = authorized

    def snapshot(self, *, stopped: bool = False) -> None:
        state: dict[str, Any] = {
            "id": self.index,
            "pid": os.getpid(),
            "started_ns": self.started,
            "time_ns": time.monotonic_ns(),
            "stopped": stopped,
            "sql_calls": self.sql_calls,
            "selects": self.selects,
            "journal_selects": self.journal,
            "pool_timeouts": self.timeouts,
            "cpu_ns": time.process_time_ns(),
            "pool_retrievals": self.pool_retrievals,
            "pool_blocked": self.pool_blocked,
            "pool_wait_ns": self.pool_wait_ns,
            "checked_out": self.pool.checkedout(),
            "max_checked_out": self.max_checked_out,
            "max_room_db_sections": None if self.hub is None else self.max_sections,
            "listener_ready": wake.listening(),
            "listener_pid": self.listener_pid,
            "room_readers": None,
            "room_subscribers": None,
            "room_queues": None,
            "queued_candidates": None,
            "queued_outbound": None,
            "queued_bytes": None,
            "room_db_sections": None,
            "slow_overflows": None,
        }
        if self.hub is not None:
            stats = self.hub.stats()
            state.update(
                room_queues=stats.subscribers,
                queued_candidates=stats.queued_candidates,
                queued_outbound=stats.queued_outbound,
                queued_bytes=stats.queued_bytes,
                room_subscribers=stats.subscribers,
                room_db_sections=stats.active_db_sections,
                slow_overflows=stats.overflows_total,
                room_readers={
                    str(key.room_id): self.hub.stats(key).active_rooms
                    for key in self.hub.active_keys()
                },
                shared_reads=stats.journal_reads_total,
                watermark_batches=stats.watermark_batches_total,
                idle_checks=stats.idle_checks_total,
            )
        if self.chat_timings is not None:
            state["chat_admissions"] = self.chat_timings.rows
        temp = self.file.with_suffix(".tmp")
        temp.write_text(json.dumps(state, separators=(",", ":")), encoding="ascii")
        temp.replace(self.file)

    async def sample(self) -> None:
        while True:
            self.snapshot()
            await asyncio.sleep(0.15)

    def _observe_capacity(self) -> None:
        self.hub = getattr(product_app.state, "room_timeline_hub", None)
        if self.hub is None:
            return
        capacity = self.hub.capacity
        database_section = capacity.database

        @asynccontextmanager
        async def counted() -> AsyncIterator[None]:
            async with database_section():
                self.max_sections = max(self.max_sections, capacity.active_db_sections)
                yield

        capacity.database = counted

    async def lifecycle(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def forward(message: Message) -> None:
            if message["type"] == "lifespan.startup.complete":
                self._observe_capacity()
                self.snapshot()
                self.snapshotter = asyncio.create_task(self.sample(), name="room-metrics")
            await send(message)

        try:
            await product_app(scope, receive, forward)
        finally:
            if self.snapshotter is not None:
                self.snapshotter.cancel()
                await asyncio.gather(self.snapshotter, return_exceptions=True)
            self.snapshot(stopped=True)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.lifecycle(scope, receive, send)
            return
        parts = scope.get("path", "").strip("/").split("/")
        if (
            self.chat_timings is not None
            and scope["type"] == "http"
            and scope["method"] == "POST"
            and len(parts) == 5
            and parts[:2] == ["api", "conversations"]
            and parts[3:] == ["ag-ui", "runs"]
        ):
            await self.chat_timings.observe(product_app, scope, receive, send)
            return
        if scope["type"] != "http" or len(parts) < 4 or parts[:2] != ["api", "rooms"]:
            await product_app(scope, receive, send)
            return
        try:
            UUID(parts[2])
        except ValueError:
            await product_app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        tag = headers.get(b"x-rooms-probe-reader")
        if tag is None or scope["method"] != "GET" or parts[-1] != "ag-ui":
            await product_app(scope, receive, send)
            return
        try:
            token = str(UUID(tag.decode("ascii")))
        except (UnicodeDecodeError, ValueError):
            await product_app(scope, receive, send)
            return
        delay = marker(self.directory, self.index, token, "delay")
        waiting = marker(self.directory, self.index, token, "blocked")
        writes = marker(self.directory, self.index, token, "sends")
        replay = marker(self.directory, self.index, token, "replay")
        expired = marker(self.directory, self.index, token, "expired")
        held_cursor = False
        is_sse = False

        async def bounded_send(message: Message) -> None:
            nonlocal is_sse, held_cursor
            if message["type"] == "http.response.start":
                media = dict(message["headers"]).get(b"content-type", b"").lower()
                is_sse = message["status"] == 200 and media.startswith(b"text/event-stream")
            if is_sse and message["type"] == "http.response.body" and message.get("body"):
                if delay.is_file():
                    waiting.write_text(str(os.getpid()), encoding="ascii")
                    try:
                        # One slow but functioning local transport. Completing each write before
                        # the 3s network deadline lets the real backlog reach its own age limit.
                        until = time.monotonic() + 1.4
                        while delay.is_file() and time.monotonic() < until:  # noqa: ASYNC110
                            await asyncio.sleep(0.025)
                    finally:
                        waiting.unlink(missing_ok=True)
                data, size = sent_data_count(message["body"]), len(message["body"])
                started = time.monotonic_ns()
                await send(message)
                # Keep only frame classification, time and size in the private fault trace.
                with writes.open("a", encoding="ascii") as out:
                    out.write(f"{started} {time.monotonic_ns()} {size} {data}\n")
                if not held_cursor and replay.is_file():
                    body = message["body"]
                    if body.startswith(b"data: ") and body.endswith(b"\n\n"):
                        frame = json.loads(body[6:])
                        if (
                            frame.get("type") == "CUSTOM"
                            and frame.get("name") == "moldy.room.cursor"
                        ):
                            held_cursor = True
                            waiting.write_text(str(os.getpid()), encoding="ascii")
                            try:
                                until = time.monotonic() + 2.7
                                while replay.is_file():  # noqa: ASYNC110 -- marker owned by caller
                                    if time.monotonic() >= until:
                                        expired.touch(mode=0o600)
                                        break
                                    await asyncio.sleep(0.01)
                            finally:
                                waiting.unlink(missing_ok=True)
                return
            await send(message)

        context_token = _probe.set(token)
        try:
            await product_app(scope, receive, bounded_send)
        finally:
            _probe.reset(context_token)


def create_app() -> ASGIApp:
    local_app_dsn(os.environ["DATABASE_URL_SYNC"])
    index = int(os.environ["ROOMS_REPLICA_INDEX"])
    if index not in (0, 1):
        raise ValueError("Expected one of two isolated timeline replicas")
    observer = ReplicaObserver(
        Path(os.environ["ROOMS_WORK_OBSERVATIONS"]).resolve(strict=True), index
    )
    observer.install()
    if os.environ.get("ROOMS_TIMELINE_FAULTS") == "true":
        observer.install_result_hold()
        observer.install_authorization_observer()
    return observer
