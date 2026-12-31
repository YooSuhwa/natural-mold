"""Graph inputs accepted from chat clients."""

from collections.abc import Mapping
from typing import Annotated, Final, TypeVar

from pydantic import AfterValidator

CHECKPOINT_TOOL_BLOCK_MARKER: Final = "moldy_blocked_tool_calls"
CHECKPOINT_BLOCK_MARKER: Final = "moldy_blocked_checkpoint_input"
OMITTED_MEDIA_KEY: Final = "moldy_omitted_media"
STEER_INPUT_MARKER: Final = "moldy_steer_input"
STEER_POSITION: Final = "moldy_steer_position"
STEER_AUTHOR: Final = "moldy_steer"
INBOX_INPUT_MARKER: Final = "moldy_inbox_input"
INBOX_AUTHOR: Final = "moldy_inbox"
GOAL_AUTHOR: Final = "moldy_goal_followup"
INBOX_STEER_AUTHOR: Final = "moldy_inbox_steer"

STEER_RECEIPTS_CHANNEL: Final = "moldy_run_steer_receipts"
CHILD_RECEIPTS_CHANNEL: Final = "moldy_child_model_receipts"
LEFT_OUT_FILES_CHANNEL: Final = "moldy_left_out_files"
"""The places of files that later requests leave out. A place is ``<message ID>:<file ID>``, with
no file ID for a lookup result. A lookup that failed is ``unread``. A place without room has the
input limit of the model then and how many characters stay."""
PRIVATE_STEER_CHANNELS: Final[frozenset[str]] = frozenset(
    (STEER_RECEIPTS_CHANNEL, CHILD_RECEIPTS_CHANNEL, LEFT_OUT_FILES_CHANNEL)
)
THINKING_PREFIX: Final = "moldy_thinking_prefix"


def agent_inbox_metadata(metadata: object) -> bool:
    return isinstance(metadata, Mapping) and metadata.get(INBOX_INPUT_MARKER) is True


def public_steer_metadata(metadata: object) -> bool:
    """Recognize the positioned root-chat input, distinct from private child instructions."""
    if not isinstance(metadata, Mapping) or metadata.get(STEER_INPUT_MARKER) is not True:
        return False
    position = metadata.get(STEER_POSITION)
    return (
        isinstance(position, Mapping)
        and position.keys() == {"message_id", "offset"}
        and (position["message_id"] is None or isinstance(position["message_id"], str))
        and type(position["offset"]) is int
        and position["offset"] >= 0
    )


def validated_steer_metadata(metadata: object) -> bool:
    if not isinstance(metadata, Mapping):
        return False
    return (metadata.keys() == {STEER_INPUT_MARKER} and metadata[STEER_INPUT_MARKER] is True) or (
        public_steer_metadata(metadata)
        and (
            metadata.keys() == {STEER_INPUT_MARKER, STEER_POSITION}
            or (
                metadata.keys() == {STEER_INPUT_MARKER, STEER_POSITION, INBOX_INPUT_MARKER}
                and agent_inbox_metadata(metadata)
            )
        )
    )


def is_omitted_user_message(message: object) -> bool:
    if not isinstance(message, dict) or message.get("role") not in ("user", "human"):
        return False
    metadata = message.get("additional_kwargs")
    return (
        message.get("content") == ""
        and isinstance(metadata, dict)
        and metadata.keys() == {OMITTED_MEDIA_KEY}
        and metadata[OMITTED_MEDIA_KEY] is True
    )


def _check_public_channels[T](values: dict[str, T]) -> dict[str, T]:
    if not PRIVATE_STEER_CHANNELS.isdisjoint(values):
        raise ValueError("Steer delivery receipts are managed by the runtime")
    pending: list[object] = [values.get("messages")]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            if CHECKPOINT_BLOCK_MARKER in item or CHECKPOINT_TOOL_BLOCK_MARKER in item:
                raise ValueError("Guardrail checkpoint decisions are managed by the runtime")
            if INBOX_INPUT_MARKER in item:
                raise ValueError("Inbox message authorship is managed by the runtime")
            if STEER_POSITION in item:
                raise ValueError("Steer positioning is managed by the runtime")
            if OMITTED_MEDIA_KEY in item:
                raise ValueError("Media omission metadata is managed by the runtime")
            pending.extend(value for key, value in item.items() if key != "content")
        elif isinstance(item, list):
            pending.extend(item)
    return values


_Value = TypeVar("_Value")
PublicGraphInput = Annotated[dict[str, _Value], AfterValidator(_check_public_channels)]
