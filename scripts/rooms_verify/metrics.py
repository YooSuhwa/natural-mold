"""Measure one window on the isolated PG16/uvicorn baseline stack."""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections import Counter
from pathlib import Path
from typing import Any

import psycopg
from process_cpu import process_cpu_seconds
from psycopg.conninfo import conninfo_to_dict

_STATEMENTS = """
    SELECT /* rooms_baseline_observer */ coalesce(sum(calls), 0),
           coalesce(sum(calls) FILTER (WHERE ltrim(query) ILIKE 'select%'), 0)
    FROM pg_stat_statements
    WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
      AND position('rooms_baseline_observer' IN query) = 0
"""
_CONNECTIONS = """
    SELECT /* rooms_baseline_observer */ count(*),
           count(*) FILTER (WHERE state = 'active'),
           count(*) FILTER (WHERE state IN ('idle in transaction', 'idle in transaction (aborted)'))
    FROM pg_stat_activity
    WHERE datname = current_database() AND backend_type = 'client backend'
      AND pid <> pg_backend_pid()
"""


def queue_waits(log: Path, offset: int, start_ns: int, end_ns: int) -> dict[str, Any]:
    count = expired = 0
    blocked = []
    with log.open("rb") as records:
        records.seek(offset)
        for record in records:
            # The API appends complete records with one write. New records that
            # arrive while reading the file belong to a later measuring window.
            ended, waited_ns, timeout = json.loads(record)
            if ended > end_ns:
                break
            if ended < start_ns:
                continue
            count += 1
            expired += timeout
            if waited_ns:
                blocked.append(waited_ns / 1_000_000)
    blocked.sort()
    # Nonblocking retrievals, including those that create a connection, have zero queue wait.
    rank = math.ceil(0.95 * count) - (count - len(blocked))
    return {
        "retrievals": count,
        "blocked": len(blocked),
        "queue_timeouts": expired,
        "p95_ms": round(blocked[rank - 1], 3) if rank > 0 else (0 if count else None),
        "blocked_p95_ms": (
            round(blocked[math.ceil(len(blocked) * 0.95) - 1], 3) if blocked else None
        ),
        "max_ms": round(blocked[-1], 3) if blocked else (0 if count else None),
    }


def admission_log(log: Path, offset: int, start_ns: int, end_ns: int) -> dict[str, Any]:
    decisions: Counter[str] = Counter()
    outcomes: Counter[str] = Counter()
    waits = []
    peak = 0
    with log.open("rb") as records:
        records.seek(offset)
        for record in records:
            row = json.loads(record)
            if row["ended_ns"] > end_ns:
                break
            if row["ended_ns"] >= start_ns:
                decisions[row["decision"]] += 1
                outcomes[row["outcome"]] += 1
                peak = max(peak, row["pending_before_arrival"])
                waits.append(row["wait_ms"])
    waits.sort()
    return {
        "decisions": dict(decisions),
        "outcomes": dict(outcomes),
        "peak_pending_before_arrival": peak,
        "wait_p95_ms": waits[math.ceil(0.95 * len(waits)) - 1] if waits else None,
        "rejected": decisions["full"] + decisions["deadline"],
    }


class Sampler:
    """Use start() / snapshot() / stop() around a phase. Stats are cumulative since start."""

    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self._peaks = [0, 0, 0]
        self._polls = 0

    def _process_seconds(self) -> tuple[float, float]:
        return (
            process_cpu_seconds(self.state["api_pid"]),
            process_cpu_seconds(self.state["pg_pid"], children=True),
        )

    async def _queries(self) -> tuple[int, int]:
        row = await (await self._db.execute(_STATEMENTS)).fetchone()
        if row is None:
            raise RuntimeError("PG16 statement statistics are unavailable")
        return int(row[0]), int(row[1])

    async def _connections(self) -> None:
        row = await (await self._db.execute(_CONNECTIONS)).fetchone()
        if row is None:
            raise RuntimeError("PG16 activity statistics are unavailable")
        self._peaks = list(map(max, self._peaks, row))
        self._polls += 1

    async def _poll(self) -> None:
        while not self._done.is_set():
            try:
                await asyncio.wait_for(self._done.wait(), timeout=0.25)
            except TimeoutError:
                await self._connections()

    async def start(self) -> None:
        info = conninfo_to_dict(self.state["pg_dsn"])
        if info["host"] != "127.0.0.1" or info["dbname"] != "moldy_e2e_scripted_rooms_baseline":
            raise ValueError("Expected the dedicated loopback Rooms test database")
        self._db = await psycopg.AsyncConnection.connect(
            self.state["pg_dsn"],
            autocommit=True,
            application_name="rooms_baseline_observer",
        )
        try:
            self._pool_log = Path(self.state["pool_metrics"])
            self._offset = self._pool_log.stat().st_size
            self._admission_log = self._pool_log.with_name("admission.jsonl")
            self._admission_offset = self._admission_log.stat().st_size
            self._initial_queries = await self._queries()
            await self._connections()
            self._initial_cpu = self._process_seconds()
            self._start_ns = time.monotonic_ns()
            self._done = asyncio.Event()
            self._poller = asyncio.create_task(self._poll())
        except BaseException:
            await self._db.close()
            raise

    async def snapshot(self) -> dict[str, Any]:
        await self._connections()
        calls, selects = await self._queries()
        api_cpu, pg_cpu = self._process_seconds()
        end_ns = time.monotonic_ns()
        seconds = (end_ns - self._start_ns) / 1_000_000_000
        return {
            "seconds": round(seconds, 4),
            "sql_calls": calls - self._initial_queries[0],
            "select_calls": selects - self._initial_queries[1],
            "api_cpu_percent": round(100 * (api_cpu - self._initial_cpu[0]) / seconds, 2),
            "pg_cpu_percent": round(100 * (pg_cpu - self._initial_cpu[1]) / seconds, 2),
            "connections": {
                "sample_count": self._polls,
                "poll_interval_ms": 250,
                "peak_open": self._peaks[0],
                "peak_active": self._peaks[1],
                "peak_idle_in_transaction": self._peaks[2],
            },
            "pool_queue": queue_waits(self._pool_log, self._offset, self._start_ns, end_ns),
            "verification_admission": admission_log(
                self._admission_log, self._admission_offset, self._start_ns, end_ns
            ),
        }

    async def stop(self) -> dict[str, Any]:
        try:
            self._done.set()
            await self._poller
            return await self.snapshot()
        finally:
            await self._db.close()
