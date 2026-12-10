"""Immutable worker contract recorded when a product Room run first binds to its input."""

from typing import Final

ROOM_CONTROL_METADATA_KEY: Final = "room_control_version"
LEGACY_ROOM_CONTROL_VERSION: Final = 5
ROOM_CONTROL_VERSION: Final = 6
SUPPORTED_ROOM_CONTROL_VERSIONS: Final = (LEGACY_ROOM_CONTROL_VERSION, ROOM_CONTROL_VERSION)


def supports_room_controls(value: object) -> bool:
    return type(value) is int and value in SUPPORTED_ROOM_CONTROL_VERSIONS


def verified_control_version(value: object, *, present: bool, room_text: bool = True) -> int | None:
    if not present:
        return None
    if not room_text or not isinstance(value, int) or not supports_room_controls(value):
        from app.conversation_gate.decisions import GateReason, GateRejected

        raise GateRejected(GateReason.INVALID_ADMISSION)
    return value
