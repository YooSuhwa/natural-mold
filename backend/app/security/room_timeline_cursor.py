"""Private, fixed-length recovery positions for an authorized Room timeline."""

import hashlib
import hmac
import json
import struct
import time
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.security.cipher import DecryptionError, decrypt, encrypt
from app.security.key_provider import get_active_key, get_keys

# Neither token width nor the public value indicates how much private activity took place.
_VALUES = struct.Struct("!QQQ32s")
_PREFIX = "mrc1."
_LIFETIME = 24 * 60 * 60
_ALPHABET = str.maketrans({"+": "-", "/": "_"})
_BASE64 = str.maketrans({"-": "+", "_": "/"})
Purpose = Literal["stream", "history", "history_after", "read_window", "read_row"]


@dataclass(frozen=True, slots=True)
class TimelinePosition:
    through: int
    position: int


def snapshot_required() -> AppError:
    return AppError("AG_UI_SNAPSHOT_REQUIRED", "현재 룸 상태를 다시 불러와 주세요.", status=409)


def _scope(
    actor: OrgContext, room_id: UUID, assignment_id: UUID | None, visibility: str, purpose: Purpose
) -> bytes:
    fields = [
        "moldy.room.timeline.v1",
        str(actor.tenant_id),
        str(actor.org_id),
        str(room_id),
        str(actor.user_id),
        str(assignment_id) if assignment_id else "summary",
        visibility,
        purpose,
    ]
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).digest()


def seal_position(
    actor: OrgContext,
    room_id: UUID,
    assignment_id: UUID | None,
    visibility: str,
    purpose: Purpose,
    position: TimelinePosition,
) -> str:
    if not 0 <= position.position <= position.through:
        raise ValueError("Invalid room journal position")
    value = _VALUES.pack(
        int(time.time()) + _LIFETIME,
        position.through,
        position.position,
        _scope(actor, room_id, assignment_id, visibility, purpose),
    )
    encrypted = encrypt("room-timeline-v1:" + value.hex(), get_active_key())
    return _PREFIX + encrypted.translate(_ALPHABET)


def open_position(
    token: str,
    actor: OrgContext,
    room_id: UUID,
    assignment_id: UUID | None,
    visibility: str,
    purpose: Purpose,
) -> TimelinePosition:
    if len(token) > 300 or not token.startswith(_PREFIX):
        raise snapshot_required()
    encoded = token[len(_PREFIX) :]
    if "+" in encoded or "/" in encoded or not encoded.isascii():
        raise snapshot_required()
    try:
        value = decrypt(encoded.translate(_BASE64), get_keys())
        tag, _, packed = value.partition(":")
        expires, through, position, scope = _VALUES.unpack(bytes.fromhex(packed))
    except (DecryptionError, UnicodeError, ValueError, struct.error):
        raise snapshot_required() from None
    expected = _scope(actor, room_id, assignment_id, visibility, purpose)
    if (
        tag != "room-timeline-v1"
        or expires <= int(time.time())
        or position > through
        or not hmac.compare_digest(scope, expected)
    ):
        raise snapshot_required()
    return TimelinePosition(through, position)
