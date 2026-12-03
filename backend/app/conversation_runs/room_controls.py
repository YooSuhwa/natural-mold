"""Immutable worker contract recorded when a product Room run first binds to its input."""

from typing import Final

ROOM_CONTROL_METADATA_KEY: Final = "room_control_version"
ROOM_CONTROL_VERSION: Final = 5


def verified_control_version(value: object, *, present: bool, room_text: bool = True) -> int | None:
    if not present:
        return None
    if not room_text or type(value) is not int or value != ROOM_CONTROL_VERSION:
        from app.conversation_gate.decisions import GateReason, GateRejected

        raise GateRejected(GateReason.INVALID_ADMISSION)
    return ROOM_CONTROL_VERSION
