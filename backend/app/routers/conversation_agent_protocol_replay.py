from __future__ import annotations

from collections.abc import AsyncGenerator, Sequence

from app.agent_runtime.protocol_events import (
    StoredProtocolEvent,
    SubscribeParams,
    format_protocol_sse,
    matches_subscription,
    protocol_event_cursor,
    stored_custom_protocol_event,
)
from app.services.conversation_protocol_replay import load_protocol_events as load_protocol_events


def _event_matches_cursor(event: StoredProtocolEvent, cursor: str) -> bool:
    return cursor in {
        event["id"],
        event["upstream_event_id"],
        protocol_event_cursor(event),
        str(event["seq"]),
    }


def _events_after_cursor(
    events: Sequence[StoredProtocolEvent],
    after_id: str | None,
) -> Sequence[StoredProtocolEvent]:
    if not after_id:
        return events
    for index, event in enumerate(events):
        if _event_matches_cursor(event, after_id):
            return events[index + 1 :]
    return events


def protocol_stale_event(
    *,
    run_id: str,
    thread_id: str,
    seq: int,
    last_event_id: str | None,
) -> StoredProtocolEvent:
    return stored_custom_protocol_event(
        run_id=run_id,
        thread_id=thread_id,
        seq=seq,
        name="stale",
        payload={
            "reason": "run_worker_lost",
            "run_id": run_id,
            "last_event_id": last_event_id,
        },
        event_id=f"{run_id}:stale",
    )


async def protocol_replay_generator(
    events: Sequence[StoredProtocolEvent],
    params: SubscribeParams,
    *,
    after_id: str | None,
    final_events: Sequence[StoredProtocolEvent] | None = None,
) -> AsyncGenerator[str, None]:
    for event in _events_after_cursor(events, after_id):
        if matches_subscription(event, params):
            yield format_protocol_sse(event)
    for event in final_events or []:
        if matches_subscription(event, params):
            yield format_protocol_sse(event)
