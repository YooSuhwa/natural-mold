"""Finish an enrolled local subscription from the transaction that closed its run."""

from __future__ import annotations

import uuid

from sqlalchemy.exc import SQLAlchemyError

from app.agent_runtime.event_broker import BrokeredEvent, EventBroker
from app.agent_runtime.langgraph_event_delivery import protocol_broker_event
from app.agent_runtime.protocol_egress import project_and_redact_protocol_data
from app.authz.conversation_scope import can_read_conversation_run_id, load_private_conversation
from app.authz.org_context import OrgContext
from app.database import tenant_session
from app.exceptions import AppError
from app.services import conversation_run_service, conversation_stream_service, trace_storage
from app.services.chat.secrets import collect_conversation_secret_values
from app.services.conversation_protocol_event_projection import (
    RawEventProjectionRequest,
    stored_events_from_raw,
)
from app.services.conversation_run_terminal_delivery import is_root_terminal, terminal_event_status


async def terminal_broker_tail(
    broker: EventBroker,
    conversation_id: uuid.UUID,
    context: OrgContext,
    *,
    cursor: str | None,
    delivered: bool,
    include_cursor: bool,
) -> list[BrokeredEvent]:
    try:
        run_id = uuid.UUID(broker.run_id)
    except ValueError:
        return []  # Older local streams can have no durable run.
    try:
        async with tenant_session(context, maker=conversation_stream_service.async_session) as db:
            conversation = await load_private_conversation(db, conversation_id, context)
            if conversation is None or not await can_read_conversation_run_id(
                db, conversation, run_id, context
            ):
                return []
            run = await conversation_run_service.get_run_for_user(
                db, conversation_id=conversation_id, run_id=run_id, context=context
            )
            if run is None or run.is_active or run.owner_generation != broker.owner_generation:
                return []
            if cursor and cursor == run.last_event_id and not include_cursor:
                return []
            record = await trace_storage.get_trace_by_msg_id(db, broker.run_id)
            if record is None or record.conversation_id != conversation_id:
                return []
            events = record.events or []
            start = 0
            if cursor:
                for index in range(len(events) - 1, -1, -1):
                    event = events[index]
                    if cursor in (event.get("id"), event.get("upstream_event_id")):
                        start = index if include_cursor else index + 1
                        break
                else:
                    # A live-only cursor may be missing from an older journal.
                    # In that case only the closing frame is known to be new.
                    if (
                        not delivered
                        or not events
                        or not is_root_terminal(events[-1], broker.run_id)
                        or terminal_event_status(events[-1]) != run.status
                    ):
                        return []
                    start = len(events) - 1
            if start >= len(events):
                return []
            secrets = await collect_conversation_secret_values(db, conversation, context)
            tail: list[BrokeredEvent] = []
            for index, event in enumerate(events[start:], start=start + 1):
                name, ident, data = event.get("event"), event.get("id"), event.get("data")
                if isinstance(name, str) and isinstance(ident, str) and isinstance(data, dict):
                    tail.append(
                        {
                            "id": ident,
                            "event": name,
                            "data": project_and_redact_protocol_data(
                                name, data, secret_values=secrets
                            ),
                        }
                    )
                else:
                    for projected in stored_events_from_raw(
                        RawEventProjectionRequest(event, record, index, secrets)
                    ):
                        tail.append(protocol_broker_event(projected))
            return tail
    except (AppError, SQLAlchemyError):
        return []
