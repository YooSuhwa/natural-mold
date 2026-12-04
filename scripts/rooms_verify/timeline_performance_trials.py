"""Drive one post a second, measure only applied groups, then disconnect every reader."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from timeline_performance_reader import RoomReader, admission, connections, snapshot_cursor
from timeline_performance_window import Timing, distribution, measure_window


@dataclass
class PublicPost:
    room_id: UUID
    message_id: str
    text: str
    start_ns: int
    commit_ns: int = 0


async def post_once(client: Any, room_id: UUID) -> PublicPost:
    from timeline_client import post

    # Consonants keep the harmless correlation value stable under entity redaction.
    syllables = "bcdfghjklmnpqrtv"
    marker = "".join(syllables[int(char, 16)] for char in uuid4().hex)
    text = f"공개 소식 {marker}"
    start = time.monotonic_ns()
    receipt = await post(client, room_id, text)
    if not receipt.get("messageId") or receipt.get("messageVersion") != 1:
        raise ValueError("Expected one created public message")
    return PublicPost(room_id, str(receipt["messageId"]), text, start)


async def readers_for(actors: Sequence[Any], rooms: Sequence[UUID]) -> list[RoomReader]:
    readers = []
    cursors = {}
    for index, (actor, room_id) in enumerate(zip(actors, rooms, strict=True)):
        replica = index % 2
        key = (id(actor), room_id, replica)
        if key not in cursors:
            cursors[key] = await snapshot_cursor(actor, room_id, replica)
        readers.append(RoomReader(actor, room_id, replica, cursors[key]))
    return readers


async def await_publications(
    readers: Sequence[RoomReader], posts: Sequence[PublicPost], deadline: float
) -> None:
    expected = [
        (reader, post) for reader in readers for post in posts if reader.room_id == post.room_id
    ]
    while time.monotonic() < deadline:
        if any(reader.fault for reader in readers):
            raise RuntimeError("Healthy Room reader dropped before all messages were applied")
        if all(post.message_id in reader.applied for reader, post in expected):
            break
        await asyncio.sleep(0.025)
    missing = sum(post.message_id not in reader.applied for reader, post in expected)
    if missing:
        raise TimeoutError(f"{missing} expected Room publications were not applied")
    if any(reader.applied[post.message_id][0] != post.text for reader, post in expected):
        raise ValueError("Public post content differed from its accepted text")


def _check_exact_sets(readers: Sequence[RoomReader], posts: Sequence[PublicPost]) -> None:
    for reader in readers:
        expected = {post.message_id for post in posts if post.room_id == reader.room_id}
        if reader.applied.keys() != expected:
            raise ValueError("The Room observer applied a post outside its committed visible group")


async def deliveries(
    stack: Any, readers: Sequence[RoomReader], posts: Sequence[PublicPost]
) -> dict:
    if not posts or not readers:
        raise ValueError("Missing expected recipients or messages")
    times = []
    for post in posts:
        post.commit_ns = await stack.commit_time(post.room_id, UUID(post.message_id))
        times.extend(
            (reader.applied[post.message_id][1] - post.commit_ns) / 1e6
            for reader in readers
            if reader.room_id == post.room_id
        )
    if any(elapsed < -2 for elapsed in times):
        raise ValueError("Client applied the message before its database commit")
    return distribution(times)


async def catch_up(
    stack: Any,
    cohort: Any,
    previous: list[RoomReader],
    timing: Timing,
    *,
    checkpoint: Callable[[dict], None] | None = None,
) -> dict:
    # No stateful call is retried; one intentional new public post lands while the
    # clients are disconnected, and each one resumes using its own applied cursor.
    posts = [
        await post_once(cohort.manager(0), room)
        for room in dict.fromkeys(r.room_id for r in previous)
    ]
    readers = [
        RoomReader(r.actor, r.room_id, 1 - r.replica, r.cursor, capture=True) for r in previous
    ]
    before = await stack.measure()
    result: dict[str, Any] = {"status": "interrupted", "switched_replicas": len(readers)}
    begin = time.monotonic_ns()
    deadline = begin / 1e9 + timing.reconnect
    try:
        async with connections(readers, seconds=timing.reconnect, simultaneous=True):
            await await_publications(readers, posts, deadline)
            _check_exact_sets(readers, posts)
            catchup_times = [
                max(r.applied[p.message_id][1] for p in posts if p.room_id == r.room_id)
                for r in readers
            ]
            trans = [list(r.transcript) for r in readers]
        result["last_apply_ms"] = (max(catchup_times) - begin) / 1e6
        result["apply_ms"] = distribution([(when - begin) / 1e6 for when in catchup_times])
        if result["last_apply_ms"] > timing.reconnect * 1000:
            raise TimeoutError("Not all Room users caught up before the deadline")
        after = await stack.measure()
        result["pool_timeouts"] = after["pool_timeouts"] - before["pool_timeouts"]
        if result["pool_timeouts"]:
            raise RuntimeError("A database checkout timed out during the Room reconnect burst")
        result["sdk_transcripts"] = await stack.verify_transcripts(trans)
        result["status"] = "passed"
        return result
    finally:
        result.update(admission(readers))
        result["applied_readers"] = sum(bool(reader.applied) for reader in readers)
        if checkpoint:
            checkpoint(result)


async def load_trial(
    stack: Any,
    cohort: Any,
    actors: Sequence[Any],
    rooms: Sequence[UUID],
    timing: Timing,
    *,
    checkpoint: Callable[[dict], None],
    while_writing: Callable[[], Coroutine[Any, Any, None]] | None = None,
    same_owner_tabs: bool = False,
) -> dict:
    readers = await readers_for(actors, rooms)
    targets = list(dict.fromkeys(rooms))
    posts: list[PublicPost] = []

    async def paced() -> None:
        start = time.monotonic()
        for i in range(timing.steady):
            target = start + i
            if posts:
                # A delayed request must not create a catch-up burst.
                target = max(target, posts[-1].start_ns / 1e9 + 1)
            await asyncio.sleep(max(0, target - time.monotonic()))
            posts.append(await post_once(cohort.manager(i % 2), targets[i % len(targets)]))

    async def workload() -> None:
        async with asyncio.TaskGroup() as group:
            group.create_task(paced())
            if while_writing:
                group.create_task(while_writing())

    result: dict[str, Any] = {
        "stage": "admitting",
        "distinct_accounts": len({reader.actor.user_id for reader in readers}),
    }
    checkpoint(result)
    try:
        async with connections(
            readers, seconds=30, simultaneous=False, single_offer=same_owner_tabs
        ) as active:
            if same_owner_tabs:
                by_replica = [sum(r.replica == i for r in active) for i in range(2)]
                result["tab_admission"] = {
                    "offered": len(readers),
                    "accepted_by_replica": by_replica,
                    "denied": len(readers) - len(active),
                    "method": "staggered single offers with all accepted tabs held open",
                    "reconnect_scope": "previously accepted tabs",
                }
                if (
                    len(readers) != 100
                    or not all(1 <= n <= 8 for n in by_replica)
                    or not all(len(r.statuses) == 1 for r in readers)
                    or sum(len(r.busy_responses) for r in readers) != len(readers) - len(active)
                ):
                    raise ValueError(
                        "Single-user tab admissions exceeded the quota or lacked a busy receipt"
                    )
            result["stage"] = "idle"
            checkpoint(result)
            result["idle"] = await measure_window(stack, active, timing.idle)
            result["stage"] = "steady"
            checkpoint(result)
            result["steady"] = await measure_window(stack, active, timing.steady, workload=workload)
            result["posts"] = len(posts)
            result["first_to_last_post_start_s"] = (posts[-1].start_ns - posts[0].start_ns) / 1e9
            await await_publications(active, posts, time.monotonic() + timing.reconnect)
            _check_exact_sets(active, posts)
            result["commit_to_client_apply_ms"] = await deliveries(stack, active, posts)
        result["stage"] = "reconnecting"
        checkpoint(result)

        def save_reconnect(recovery: dict) -> None:
            result["reconnect"] = recovery
            checkpoint(result)

        await catch_up(stack, cohort, active, timing, checkpoint=save_reconnect)
        result["stage"] = "completed"
        return result
    finally:
        result["normal_admission"] = admission(readers)
        active_readers = [reader for reader in readers if reader.opened_ns]
        if observed := [len(reader.applied) for reader in active_readers]:
            result["posts_observed_per_accepted_reader"] = distribution(observed)
            result["expected_deliveries"] = sum(
                reader.room_id == p.room_id for reader in active_readers for p in posts
            )
            result["applied_deliveries"] = sum(observed)
        result["writes_accepted"] = len(posts)
        checkpoint(result)
