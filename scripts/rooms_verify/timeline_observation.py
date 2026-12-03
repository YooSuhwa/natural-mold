"""Read time windows and control a single stream in the disposable two-replica lane."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg.conninfo import conninfo_to_dict

_QUERY_COUNTS = """
    SELECT coalesce(sum(calls), 0)::bigint,
           coalesce(sum(calls) FILTER (WHERE ltrim(query) ~* '^(select|with)\\M'), 0)::bigint
    FROM pg_stat_statements
    WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
      AND userid = (SELECT oid FROM pg_roles WHERE rolname = 'moldy_gate_web')
"""
_ACTIVITY = """
    SELECT count(*)::int, count(*) FILTER (WHERE state = 'active')::int,
           count(*) FILTER (WHERE state IN ('idle in transaction',
                                            'idle in transaction (aborted)'))::int
    FROM pg_stat_activity
    WHERE datname = current_database() AND usename = 'moldy_gate_web'
      AND backend_type = 'client backend'
"""
_IDLE_TXNS = """
    SELECT pid, CASE WHEN application_name IN
        ('rooms_timeline_orchestrator','rooms_timeline_api_0','rooms_timeline_api_1',
         'rooms_timeline_worker') THEN application_name
         WHEN application_name='' THEN 'unspecified' ELSE 'other' END,
        (extract(epoch FROM (clock_timestamp()-xact_start))*1000)::bigint,
        (extract(epoch FROM (clock_timestamp()-state_change))*1000)::bigint,
        CASE WHEN state = 'idle in transaction (aborted)' THEN 'aborted' ELSE 'idle' END,
        CASE
          WHEN ltrim(query) ~* '^(begin|start transaction)\\M' THEN 'begin'
          WHEN query ~* '\\mpg_(try_)?advisory_(xact_)?lock\\M' THEN 'advisory_lock'
          WHEN query ~* '\\mset_config\\M' THEN 'setting'
          WHEN query ~* '\\mroom_(events|messages|member_periods|stream_state)\\M'
            THEN 'room_read_or_write'
          WHEN ltrim(query) ~* '^(select|with)\\M' THEN 'select'
          WHEN ltrim(query) ~* '^(insert|update|delete)\\M' THEN 'write'
          WHEN ltrim(query) ~* '^set\\M' THEN 'set'
          ELSE 'other'
        END, client_port,
        (SELECT max(CASE ((classid::bigint << 32) | objid::bigint)
                      WHEN %s THEN 'skill_evaluation_worker' WHEN %s THEN 'scheduler' END)
           FROM pg_locks
          WHERE pg_locks.pid=activity.pid AND locktype='advisory' AND objsubid=1 AND granted)
      FROM pg_stat_activity AS activity
      WHERE datname=current_database() AND usename='moldy_gate_web'
        AND backend_type='client backend'
        AND state IN ('idle in transaction','idle in transaction (aborted)')
      ORDER BY xact_start, pid
"""
_LOCAL = {"localhost", "127.0.0.1", "::1"}
_TERMINAL_CODES = {"AG_UI_READ_DENIED", "AG_UI_SNAPSHOT_REQUIRED", "AG_UI_READ_UNAVAILABLE"}


def local_app_dsn(dsn: str) -> dict[str, str]:
    values = {key: str(value) for key, value in conninfo_to_dict(dsn).items()}
    if (
        values.get("host") not in _LOCAL
        or values.get("user") != "moldy_gate_web"
        or not values.get("port", "").isdecimal()
        or values.get("dbname") != f"moldy_e2e_scripted_agui_{values['port']}"
    ):
        raise ValueError("Timeline observation requires the private native PostgreSQL instance")
    return values


def marker(directory: Path, index: int, tag: str, action: str) -> Path:
    if index not in (0, 1) or action not in {
        "delay",
        "blocked",
        "sends",
        "checks",
        "replay",
        "expired",
    }:
        raise ValueError("Invalid replica or observer action")
    return directory / f"stream-{index}-{UUID(tag)}-{action}"


def sent_data_count(chunk: bytes) -> int:
    """Count transmitted product frames; an undecodable, partial or unknown frame is data."""
    normalized = chunk.replace(b"\r\n", b"\n")
    if not normalized.endswith(b"\n\n"):
        return 1
    count = 0
    for record in normalized.split(b"\n\n"):
        lines = [line for line in record.splitlines() if line and not line.startswith(b":")]
        if not lines:  # SSE heartbeat
            continue
        data = b"\n".join(line[5:].lstrip(b" ") for line in lines if line.startswith(b"data:"))
        try:
            frame = json.loads(data)
        except (UnicodeDecodeError, ValueError):
            count += 1
            continue
        if not isinstance(frame, dict):
            count += 1
            continue
        kind = frame.get("type")
        if (
            kind == "RUN_ERROR"
            and frame.get("code") in _TERMINAL_CODES
            and frame.get("message") == "Room observation ended."
            and frame.keys() <= {"type", "code", "message", "timestamp"}
        ):
            continue
        if (
            kind == "RUN_FINISHED"
            and frame.keys() <= {"type", "threadId", "runId", "timestamp"}
            and isinstance(frame.get("runId"), str)
            and frame["runId"].startswith("mroom1:subscribe:")
        ):
            continue
        count += 1
    return count


class TimelineObservations:
    """Use the fixture admin on its Unix socket; expose no privileged resources to API workers."""

    def __init__(self, directory: Path, app_db_sync_url: str) -> None:
        self.directory = directory.resolve(strict=True)
        self.app = local_app_dsn(app_db_sync_url)
        dsn = os.environ["ROOMS_FIXTURE_ADMIN_URL"]
        admin = {key: str(value) for key, value in conninfo_to_dict(dsn).items()}
        if (
            admin.get("user") != "moldy_gate_admin"
            or admin.get("dbname") != self.app["dbname"]
            or admin.get("port") != self.app["port"]
            or not Path(admin.get("host", "")).match("/tmp/moldy-agui-pg-*/sock")  # noqa: S108
        ):
            raise ValueError("Timeline observer requires this fixture's private admin socket")
        self._admin = dsn
        self._has_stats: bool | None = None

    async def _connect(self) -> psycopg.AsyncConnection:
        return await psycopg.AsyncConnection.connect(
            self._admin,
            autocommit=True,
            connect_timeout=4,
            application_name="rooms_timeline_observer",
            options="-c statement_timeout=5000",
        )

    def _replicas(self) -> list[dict[str, Any]]:
        output = []
        for index in range(2):
            files = list(self.directory.glob(f"replica-{index}-*.json"))
            if not files:
                raise RuntimeError(f"Replica {index} has not reported measurements")
            history = [json.loads(path.read_bytes()) for path in files]
            latest = max(history, key=lambda row: row["started_ns"])
            if latest["stopped"] or time.monotonic_ns() - latest["time_ns"] > 5_000_000_000:
                raise RuntimeError(f"Replica {index} observation is no longer live")
            latest = latest.copy()
            for key in ("selects", "journal_selects", "pool_timeouts", "sql_calls"):
                latest[key] = sum(row[key] for row in history)
            latest["max_checked_out"] = max(row["max_checked_out"] for row in history)
            if latest["max_room_db_sections"] is not None:
                latest["max_room_db_sections"] = max(
                    row["max_room_db_sections"] or 0 for row in history
                )
            output.append(latest)
        return output

    async def measure(self) -> dict[str, Any]:
        replicas = await asyncio.to_thread(self._replicas)
        async with await self._connect() as connection:
            if self._has_stats is None:
                table = await (
                    await connection.execute(
                        "SELECT to_regclass('public.pg_stat_statements') IS NOT NULL"
                    )
                ).fetchone()
                self._has_stats = table is not None and bool(table[0])
            activity = await (await connection.execute(_ACTIVITY)).fetchone()
            if activity is None:
                raise RuntimeError("PostgreSQL did not report application connections")
            pg_counts = None
            if self._has_stats:
                pg_counts = await (await connection.execute(_QUERY_COUNTS)).fetchone()
        return {
            "time_ns": time.monotonic_ns(),
            "selects": pg_counts[1] if pg_counts else sum(r["selects"] for r in replicas),
            "sql_calls": pg_counts[0] if pg_counts else sum(r["sql_calls"] for r in replicas),
            "select_count_source": "pg_stat_statements" if pg_counts else "api_sqlalchemy",
            "journal_selects": sum(row["journal_selects"] for row in replicas),
            "pool_timeouts": sum(row["pool_timeouts"] for row in replicas),
            "connections": activity[0],
            "active_connections": activity[1],
            "idle_in_transaction": activity[2],
            "replicas": replicas,
        }

    async def idle_transactions(self) -> list[dict[str, Any]]:
        """Private fixture session ages and known query families, with all SQL withheld."""
        async with await self._connect() as connection:
            rows = await (
                await connection.execute(_IDLE_TXNS, (0x4D4F4C445945564C, 0x4D4F4C4459534348))
            ).fetchall()
        keys = (
            "backend_pid",
            "app",
            "transaction_ms",
            "idle_ms",
            "state",
            "query_family",
            "port",
            "leader",
        )
        return [dict(zip(keys, row, strict=True)) for row in rows]

    async def commit_time(self, room_id: UUID | str, message_id: UUID | str) -> int:
        """Return the immutable insert transaction's PG commit on the host monotonic clock."""
        return await self._committed_at(
            """SELECT (extract(epoch FROM pg_xact_commit_timestamp(xmin)) * 1000000000)::bigint
               FROM room_events WHERE room_id=%s AND message_id=%s AND kind='message.posted'
               ORDER BY seq LIMIT 1""",
            room_id,
            message_id,
        )

    async def revocation_time(self, room_id: UUID | str, period_id: UUID | str) -> int:
        """Return when the now-closed authorization period was last written to PostgreSQL."""
        return await self._committed_at(
            """SELECT (extract(epoch FROM pg_xact_commit_timestamp(xmin)) * 1000000000)::bigint
               FROM room_member_periods WHERE room_id=%s AND id=%s AND ended_at IS NOT NULL""",
            room_id,
            period_id,
        )

    async def _committed_at(
        self, query: LiteralString, room_id: UUID | str, row_id: UUID | str
    ) -> int:
        async with await self._connect() as connection:
            data = await connection.execute(query, (UUID(str(room_id)), UUID(str(row_id))))
            row = await data.fetchone()
        if row is None or row[0] is None:
            raise RuntimeError("No durable transaction timestamp for this fixture row")
        # PostgreSQL and both clients run on this host. Reject a clock pair sampled across a stall.
        for _ in range(3):
            before = time.monotonic_ns()
            wall = time.time_ns()
            after = time.monotonic_ns()
            if after - before <= 1_000_000:
                return int(row[0]) + (before + after) // 2 - wall
        raise RuntimeError("Clock sampling was interrupted")

    def _sends(self, replica: int, tag: str) -> list[tuple[int, int, int, int]]:
        path = marker(self.directory, replica, tag, "sends")
        rows = []
        if path.is_file():
            for line in path.read_text(encoding="ascii").splitlines():
                started, completed, size, data = map(int, line.split())
                rows.append((started, completed, size, data))
        return rows

    def sent_chunks(self, replica: int, tag: str, since_ns: int) -> list[tuple[int, int]]:
        """Successful tagged writes completed since the given monotonic time."""
        return [(end, size) for _, end, size, _ in self._sends(replica, tag) if end >= since_ns]

    def sent_data_after(self, replica: int, tag: str, since_ns: int) -> int:
        """Count new data writes initiated after the cutoff."""
        return sum(data for start, _, _, data in self._sends(replica, tag) if start >= since_ns)

    def frame_authorizations(self, replica: int, tag: str, since_ns: int) -> dict[str, int]:
        """Summarize only product send-time decisions, relative to the same host clock."""
        path = marker(self.directory, replica, tag, "checks")
        if not path.is_file():
            raise RuntimeError("No real frame authorization was observed on this tagged stream")
        rows = [
            tuple(map(int, line.split())) for line in path.read_text(encoding="ascii").splitlines()
        ]
        return {
            "total": len(rows),
            "allowed_before": sum(end < since_ns and allow == 1 for _, end, allow in rows),
            "allowed_overlapping_commit": sum(
                start < since_ns <= end and allow == 1 for start, end, allow in rows
            ),
            "allowed_started_after": sum(
                start >= since_ns and allow == 1 for start, _, allow in rows
            ),
            "denied_started_after": sum(
                start >= since_ns and allow == 0 for start, _, allow in rows
            ),
            "failed_started_after": sum(
                start >= since_ns and allow == -1 for start, _, allow in rows
            ),
        }

    @asynccontextmanager
    async def pause_results(self, requester: UUID | str) -> AsyncIterator[None]:
        """Hold this requester's collector before its transaction in a fault fixture."""
        flag = self.directory / f"pause-result-{UUID(str(requester))}"
        await asyncio.to_thread(flag.touch, mode=0o600, exist_ok=False)
        try:
            yield
        finally:
            await asyncio.to_thread(flag.unlink, missing_ok=True)

    async def result_waiting(self, requester: UUID | str) -> None:
        pattern = f"held-result-{UUID(str(requester))}-*"
        async with asyncio.timeout(30):
            while not any(self.directory.glob(pattern)):  # noqa: ASYNC110 -- distinct process
                await asyncio.sleep(0.05)

    @asynccontextmanager
    async def pause_after_replay_cursor(self, replica: int, tag: str) -> AsyncIterator[None]:
        """Pause after a real cursor reaches the socket and before the next frame authorizes."""
        flag = marker(self.directory, replica, tag, "replay")
        expired = marker(self.directory, replica, tag, "expired")
        await asyncio.to_thread(flag.touch, mode=0o600, exist_ok=False)
        try:
            yield
        finally:
            await asyncio.to_thread(flag.unlink, missing_ok=True)
        if expired.exists():
            raise TimeoutError("Revocation did not complete in the replay barrier window")

    async def delay_writes(self, replica: int, tag: str) -> None:
        path = marker(self.directory, replica, tag, "delay")
        await asyncio.to_thread(path.touch, mode=0o600, exist_ok=False)

    async def resume_writes(self, replica: int, tag: str) -> None:
        await asyncio.to_thread(
            marker(self.directory, replica, tag, "delay").unlink, missing_ok=True
        )

    async def wait_blocked(self, replica: int, tag: str, *, seconds: float = 5) -> None:
        path = marker(self.directory, replica, tag, "blocked")
        pid = str((await asyncio.to_thread(self._replicas))[replica]["pid"])
        async with asyncio.timeout(seconds):
            while True:
                try:
                    if await asyncio.to_thread(path.read_text, encoding="ascii") == pid:
                        return
                except FileNotFoundError:
                    pass
                await asyncio.sleep(0.025)

    async def interrupt_listener(self, replica: int) -> dict[str, int]:
        """Disconnect precisely this API's detached LISTEN backend in our throwaway database."""
        if replica not in (0, 1):
            raise ValueError("Expected one of the two local replicas")
        snapshot = (await asyncio.to_thread(self._replicas))[replica]
        if not snapshot["listener_ready"] or not (pid := snapshot["listener_pid"]):
            raise RuntimeError("The selected replica has no confirmed LISTEN backend")
        async with await self._connect() as connection:
            row = await (
                await connection.execute(
                    """SELECT pg_terminate_backend(pid, 1500) FROM pg_stat_activity
                   WHERE pid=%s AND datname=current_database() AND usename='moldy_gate_web'
                     AND backend_type='client backend' AND client_addr='127.0.0.1'::inet
                     AND pid<>pg_backend_pid()""",
                    (pid,),
                )
            ).fetchone()
            if row != (True,):
                raise RuntimeError("Selected replica's listening connection no longer exists")
        async with asyncio.timeout(3):
            while (await asyncio.to_thread(self._replicas))[replica]["listener_ready"]:  # noqa: ASYNC110
                await asyncio.sleep(0.05)
        return {
            "replica": replica,
            "previous_listener_pid": pid,
            "interrupted_ns": time.monotonic_ns(),
        }
