from __future__ import annotations

from dataclasses import dataclass

from langgraph.constants import START
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import ConflictError
from app.models.conversation import Conversation
from app.models.conversation_history import (
    ConversationHistoryCheckpoint,
    ConversationHistoryEvent,
    ConversationHistoryManifest,
)
from app.schemas.conversation_history import (
    ConversationHistoryCheckpointResponse,
    ConversationHistoryEventResponse,
    ConversationHistoryManifestResponse,
    JsonValue,
)
from app.team.context import require_derived_read


@dataclass(frozen=True, slots=True)
class ConversationHistoryContent:
    manifest: ConversationHistoryManifestResponse | None
    messages: list[JsonValue]
    branches: list[JsonValue]
    state: dict[str, JsonValue]
    trace: dict[str, JsonValue]
    checkpoints: list[JsonValue]
    events: list[ConversationHistoryEventResponse]


async def read_purged_history_content(
    db: AsyncSession,
    conversation: Conversation,
) -> ConversationHistoryContent:
    """Read the complete sanitized manifest without hydrating a deleted Agent."""
    await require_derived_read(db, conversation)
    manifest = await db.scalar(
        select(ConversationHistoryManifest).where(
            ConversationHistoryManifest.conversation_id == conversation.id,
            ConversationHistoryManifest.schema_version == 1,
            ConversationHistoryManifest.state == "complete",
        )
    )
    if manifest is None:
        raise ConflictError(
            "CONVERSATION_HISTORY_INCOMPLETE",
            "Purged conversation has no complete retained history manifest",
        )
    checkpoints = list(
        await db.scalars(
            select(ConversationHistoryCheckpoint)
            .where(ConversationHistoryCheckpoint.manifest_id == manifest.id)
            .order_by(
                ConversationHistoryCheckpoint.checkpoint_namespace,
                ConversationHistoryCheckpoint.checkpoint_id,
            )
        )
    )
    try:
        retained_checkpoints = [_public_retained_checkpoint(row) for row in checkpoints]
    except ValidationError as exc:
        raise ConflictError(
            "CONVERSATION_HISTORY_INVALID",
            "Retained checkpoint does not match the history contract",
        ) from exc
    events = list(
        await db.scalars(
            select(ConversationHistoryEvent)
            .where(ConversationHistoryEvent.manifest_id == manifest.id)
            .order_by(
                ConversationHistoryEvent.assistant_message_id,
                ConversationHistoryEvent.sequence_start,
            )
        )
    )
    active = next((row for row in retained_checkpoints if row.branch.get("active") is True), None)
    current = active or (retained_checkpoints[-1] if retained_checkpoints else None)
    checkpoint_payloads: list[JsonValue] = [
        row.model_dump(mode="json") for row in retained_checkpoints
    ]
    return ConversationHistoryContent(
        ConversationHistoryManifestResponse.model_validate(manifest),
        list(current.messages) if current is not None else [],
        [row.branch for row in retained_checkpoints],
        dict(current.channel_values) if current is not None else {},
        dict(current.trace) if current is not None else {},
        checkpoint_payloads,
        [ConversationHistoryEventResponse.model_validate(row) for row in events],
    )


def _public_retained_checkpoint(
    row: ConversationHistoryCheckpoint,
) -> ConversationHistoryCheckpointResponse:
    checkpoint = ConversationHistoryCheckpointResponse.model_validate(row)
    if START not in checkpoint.channel_values:
        return checkpoint
    values = {key: value for key, value in checkpoint.channel_values.items() if key != START}
    return checkpoint.model_copy(update={"channel_values": values})


__all__ = ["ConversationHistoryContent", "read_purged_history_content"]
