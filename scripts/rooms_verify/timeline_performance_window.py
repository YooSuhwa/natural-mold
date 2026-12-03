"""Compute S10 windows from client lifetimes and the two real API processes."""

from __future__ import annotations

import asyncio
import json
import math
import os
import time
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from process_cpu import process_cpu_seconds


class Connected(Protocol):
    opened_ns: int
    closed_ns: int


@dataclass(frozen=True, slots=True)
class Timing:
    idle: int
    steady: int
    reconnect: int
    latency_ms: int
    chat_samples: int
    normal_target_ratio: float
    normal_limit_ratio: float
    sql_reduction: float
    database_limit: int
    queue_age_ms: int

    @classmethod
    def configured(cls) -> Timing:
        budget = json.loads(Path(__file__).with_name("stream-budget.v1.json").read_bytes())[
            "rooms_s10_s11_candidate"
        ]
        targets = budget["targets"]
        if budget["api_replicas"] != 2 or targets["steady_writes_per_second"] != 1:
            raise ValueError("The performance lane requires two replicas and one post per second")
        return cls(
            targets["idle_window_seconds"],
            targets["steady_write_window_seconds"],
            targets["reconnect_all_readers_within_seconds"],
            targets["commit_to_client_apply_p95_ms"],
            targets["normal_chat_turns_per_window"],
            1 + targets["non_rooms_p95_increase_percent"] / 100,
            1 + targets["non_rooms_p95_max_increase_percent"] / 100,
            targets["idle_select_per_reader_reduction_percent"] / 100,
            budget["pool_per_replica"]["rooms_simultaneous_db_sections"],
            budget["outbound_queue_per_reader"]["max_age_ms"],
        )


def distribution(values: Sequence[float]) -> dict[str, Any]:
    if not values:
        raise ValueError("The measurement produced no samples")
    ordered = sorted(values)
    return {
        "samples": len(ordered),
        "p50": round(ordered[math.ceil(0.5 * len(ordered)) - 1], 3),
        "p95": round(ordered[math.ceil(0.95 * len(ordered)) - 1], 3),
        "max": round(ordered[-1], 3),
    }


async def measure_window(
    stack: Any,
    readers: Sequence[Connected],
    seconds: int,
    *,
    workload: Callable[[], Coroutine[Any, Any, None]] | None = None,
) -> dict[str, Any]:
    async def sample() -> None:
        start = time.monotonic()
        while True:
            remaining = seconds - (time.monotonic() - start)
            if remaining <= 0:
                return
            await asyncio.sleep(min(1, remaining))
            samples.append(await stack.measure())

    # Count only this disposable postmaster, including its live and reaped backends.
    pg_pid = int(os.environ["ROOMS_TEST_PG_PID"])
    start_pg_seconds = await asyncio.to_thread(process_cpu_seconds, pg_pid, children=True)
    pg_begin = time.monotonic()
    start_snapshot = await stack.measure()
    samples = [start_snapshot]
    async with asyncio.TaskGroup() as group:
        group.create_task(sample())
        if workload is not None:
            group.create_task(workload())
    end = await stack.measure()
    samples.append(end)
    end_pg_seconds = await asyncio.to_thread(process_cpu_seconds, pg_pid, children=True)
    pg_duration = time.monotonic() - pg_begin
    begin_ns = int(start_snapshot["time_ns"])
    end_ns = int(end["time_ns"])
    duration = (end_ns - begin_ns) / 1e9
    if duration < seconds - 0.1:
        raise ValueError("Observation window shorter than planned")
    intervals = [
        max(0, min(end_ns, reader.closed_ns or end_ns) - max(begin_ns, reader.opened_ns))
        for reader in readers
        if reader.opened_ns
    ]
    seconds_read = sum(intervals) / 1e9
    if not seconds_read:
        raise ValueError("The observation had no accepted reader-seconds")
    replicas = []
    for index, first in enumerate(start_snapshot["replicas"]):
        entries = [sample["replicas"][index] for sample in samples]
        last = entries[-1]
        hub_observed = all(row["room_readers"] is not None for row in entries)
        replicas.append(
            {
                "id": first["id"],
                "cpu_percent": round(
                    100 * (last["cpu_ns"] - first["cpu_ns"]) / (last["time_ns"] - first["time_ns"]),
                    2,
                ),
                "sampled_peak_queued_bytes": max(row["queued_bytes"] for row in entries)
                if hub_observed
                else None,
                "pool_retrievals": last["pool_retrievals"] - first["pool_retrievals"],
                "pool_blocked_retrievals": last["pool_blocked"] - first["pool_blocked"],
                "pool_wait_ms": round((last["pool_wait_ns"] - first["pool_wait_ns"]) / 1e6, 3),
                "observation_seconds": (last["time_ns"] - first["time_ns"]) / 1e9,
                "selects": last["selects"] - first["selects"],
                "journal_selects": last["journal_selects"] - first["journal_selects"],
                "shared_journal_page_reads": last["shared_reads"] - first["shared_reads"]
                if hub_observed
                else None,
                "watermark_batches": last["watermark_batches"] - first["watermark_batches"]
                if hub_observed
                else None,
                "idle_authority_checks": last["idle_checks"] - first["idle_checks"]
                if hub_observed
                else None,
                "pool_timeouts": last["pool_timeouts"] - first["pool_timeouts"],
                "sampled_peak_checked_out": max(row["checked_out"] for row in entries),
                "process_max_checked_out": last.get("max_checked_out"),
                "process_max_room_db_sections": last.get("max_room_db_sections"),
                "peak_room_db_sections": max(row["room_db_sections"] for row in entries)
                if hub_observed
                else None,
                "peak_room_reader_loops": {
                    room: max(row["room_readers"].get(room, 0) for row in entries)
                    for room in {room for row in entries for room in row["room_readers"]}
                }
                if hub_observed
                else None,
                "slow_overflows": last["slow_overflows"] - first["slow_overflows"]
                if hub_observed
                else None,
            }
        )
    api_selects = sum(r["selects"] for r in replicas)
    selects = end["selects"] - start_snapshot["selects"]
    if end["select_count_source"] != "pg_stat_statements" or selects < 0:
        raise ValueError("PostgreSQL must supply cumulative application-role SELECT counts")
    return {
        "seconds": round(duration, 3),
        "pg_cpu_percent": round(100 * (end_pg_seconds - start_pg_seconds) / pg_duration, 2),
        "sampled_peak_active_connections": max(row["active_connections"] for row in samples),
        "sampled_peak_open_connections": max(row["connections"] for row in samples),
        "readers": len(readers),
        "accepted_reader_seconds": round(seconds_read, 3),
        "selects_per_accepted_reader_second": selects / seconds_read,
        "total_selects": selects,
        "select_source": end["select_count_source"],
        "api_selects": api_selects,
        "api_selects_per_accepted_reader_second": api_selects / seconds_read,
        "journal_selects": sum(r["journal_selects"] for r in replicas),
        "pool_timeouts": sum(r["pool_timeouts"] for r in replicas),
        "replicas": replicas,
    }
