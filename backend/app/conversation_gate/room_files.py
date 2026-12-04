"""Inspect a bounded UTF-8 room material before its first object or metadata write."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import Final, Literal
from uuid import UUID

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import Direction, GatePolicy
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES

MAX_ROOM_FILE_BYTES: Final = MAX_QUEUE_INPUT_BYTES
_SUFFIX_TYPES: Final = {".txt": "text/plain", ".md": "text/markdown"}
_KEY: Final = secrets.token_bytes(32)
FileOperation = Literal["upload", "generate", "publish", "read", "reference", "rename"]


@dataclass(frozen=True, slots=True)
class RoomFileScope:
    tenant_id: UUID
    room_id: UUID
    actor_id: UUID
    operation: FileOperation
    subject_id: UUID


@dataclass(frozen=True, slots=True)
class InspectedRoomFile:
    scope: RoomFileScope
    direction: Direction
    policy_version: str
    detector_version: str
    filename: str = field(repr=False)
    media_type: str
    content: bytes = field(repr=False)
    sha256: str
    seal: bytes = field(default=b"", repr=False, compare=False)

    @property
    def size(self) -> int:
        return len(self.content)


def room_file_media_type(filename: str) -> str:
    if not filename or filename.startswith(".") or filename != filename.strip():
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    if len(filename) > 120 or any(
        c in "/\\:" or unicodedata.category(c).startswith("C") for c in filename
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    suffix = PurePosixPath(filename).suffix.casefold()
    if suffix not in _SUFFIX_TYPES:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return _SUFFIX_TYPES[suffix]


def _signature(value: InspectedRoomFile) -> bytes:
    scope = value.scope
    payload = json.dumps(
        [
            scope.tenant_id.hex,
            scope.room_id.hex,
            scope.actor_id.hex,
            scope.operation,
            scope.subject_id.hex,
            value.policy_version,
            value.detector_version,
            value.direction,
            value.filename,
            value.media_type,
            value.sha256,
        ],
        separators=(",", ":"),
    ).encode()
    return hmac.digest(_KEY, payload, "sha256")


async def inspect_room_file(
    policy: GatePolicy,
    *,
    scope: RoomFileScope,
    filename: str,
    media_type: str,
    content: bytes,
    direction: Direction,
) -> InspectedRoomFile:
    if (
        scope.tenant_id != policy.tenant_id
        or policy.surface != "room_text"
        or not policy.matches_ingress_read(policy.version)
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if not isinstance(content, bytes) or len(content) > MAX_ROOM_FILE_BYTES:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    name = unicodedata.normalize("NFC", filename)
    declared = [part.strip().casefold() for part in media_type.split(";")]
    if declared[1:] not in ([], ["charset=utf-8"]) or room_file_media_type(name) != declared[0]:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    media_type = declared[0]
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    if content.lstrip().startswith(b"%PDF-") or any(
        unicodedata.category(c) == "Cc" and c not in "\r\n\t" for c in text
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    safe_name = await inspect_text(policy, name, direction=direction)
    # An email detector can correctly redact the entire basename including its extension.
    # Restore only the already admitted type, never any part of the original stem.
    suffix = PurePosixPath(name).suffix.casefold()
    if safe_name != name and not safe_name.casefold().endswith(suffix):
        safe_name += suffix
    if room_file_media_type(safe_name) != media_type:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    safe_bytes = (await inspect_text(policy, text, direction=direction)).encode()
    if len(safe_bytes) > MAX_ROOM_FILE_BYTES:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    value = InspectedRoomFile(
        scope,
        direction,
        policy.version,
        policy.detector_version,
        safe_name,
        media_type,
        safe_bytes,
        hashlib.sha256(safe_bytes).hexdigest(),
    )
    return replace(value, seal=_signature(value))


def require_checked_file(
    value: InspectedRoomFile, *, scope: RoomFileScope, policy: GatePolicy, direction: Direction
) -> None:
    if (
        not isinstance(value, InspectedRoomFile)
        or value.scope != scope
        or scope.tenant_id != policy.tenant_id
        or value.direction != direction
        or policy.surface != "room_text"
        or not policy.matches_ingress_read(policy.version)
        or not hmac.compare_digest(value.seal, _signature(value))
        or hashlib.sha256(value.content).hexdigest() != value.sha256
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if (value.policy_version, value.detector_version) != (policy.version, policy.detector_version):
        raise GateRejected(GateReason.STALE_POLICY)
