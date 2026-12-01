from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass

from pydantic import TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_events import StoredProtocolEvent, resequence_protocol_events
from app.authz.conversation_scope import load_private_conversation
from app.authz.org_context import OrgContext
from app.error_codes import conversation_not_found
from app.models.conversation import Conversation
from app.models.message_event import MessageEvent
from app.schemas.conversation_history import JsonValue
from app.services import trace_storage
from app.services.chat import secrets as chat_secrets
from app.services.conversation_protocol_event_projection import (
    RawEventProjectionRequest,
    stored_events_from_raw,
)

_JSON_MAPPING = TypeAdapter(dict[str, JsonValue])


@dataclass(frozen=True, slots=True)
class LiveProtocolEventsRequest:
    db: AsyncSession
    conversation: Conversation
    context: OrgContext
    secret_values: Collection[str] | None = None


async def load_live_protocol_events(
    request: LiveProtocolEventsRequest,
) -> list[StoredProtocolEvent]:
    if request.conversation.agent_lifecycle_state == "purged":
        raise ValueError("purged conversations require retained protocol events")
    secrets = request.secret_values
    if secrets is None:
        secrets = tuple(
            await chat_secrets.collect_conversation_secret_values(
                request.db,
                request.conversation,
                request.context,
            )
        )
    records = await trace_storage.get_readable_conversation_traces(
        request.db, request.conversation, request.context
    )
    events: list[StoredProtocolEvent] = []
    for record in records:
        for index, raw in enumerate(
            await trace_storage.load_events(request.db, record),
            start=1,
        ):
            parsed = _JSON_MAPPING.validate_python(raw, strict=True)
            events.extend(
                stored_events_from_raw(RawEventProjectionRequest(parsed, record, index, secrets))
            )
    return resequence_protocol_events(events)


def parse_stored_event_mapping(raw: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    return _JSON_MAPPING.validate_python(raw, strict=True)


def project_recorded_protocol_frame(
    raw: Mapping[str, JsonValue],
    *,
    record: MessageEvent,
    fallback_seq: int,
    secret_values: Collection[str] | None = None,
) -> list[StoredProtocolEvent]:
    return stored_events_from_raw(
        RawEventProjectionRequest(
            parse_stored_event_mapping(raw),
            record,
            fallback_seq,
            secret_values,
        )
    )


async def load_protocol_events(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    *,
    context: OrgContext,
    secret_values: Collection[str] | None = None,
) -> list[StoredProtocolEvent]:
    conversation = await load_private_conversation(db, conversation_id, context)
    if conversation is None:
        raise conversation_not_found()
    if conversation.agent_lifecycle_state == "purged":
        from app.services.conversation_history_content import read_purged_history_content

        retained = await read_purged_history_content(db, conversation)
        events: list[StoredProtocolEvent] = []
        for retained_event in retained.events:
            record = MessageEvent(
                conversation_id=conversation.id,
                assistant_msg_id=retained_event.assistant_message_id,
                events=[],
            )
            for index, raw in enumerate(retained_event.events, start=1):
                if isinstance(raw, Mapping):
                    events.extend(
                        project_recorded_protocol_frame(
                            raw,
                            record=record,
                            fallback_seq=index,
                            secret_values=(),
                        )
                    )
        return resequence_protocol_events(events)
    return await load_live_protocol_events(
        LiveProtocolEventsRequest(db, conversation, context, secret_values)
    )


__all__ = [
    "LiveProtocolEventsRequest",
    "load_live_protocol_events",
    "load_protocol_events",
    "project_recorded_protocol_frame",
    "parse_stored_event_mapping",
]
