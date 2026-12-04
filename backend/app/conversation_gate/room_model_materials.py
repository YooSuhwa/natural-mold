"""Inspect selected Room file versions and bind them to a checked provider request."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import UUID

from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import HumanMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_text import read_room_text_policy, recheck_room_policy
from app.database import tenant_session
from app.models.room import RoomFileVersion
from app.models.room_work import RoomAssignment
from app.services.room_file_materials import assignment_file_ids, read_assignment_file


@dataclass(frozen=True, slots=True)
class _MaterialSend:
    room: RoomExecutionContext
    policy: GatePolicy
    files: tuple[tuple[UUID, bytes], ...]


_sending: ContextVar[_MaterialSend | None] = ContextVar("room_material_send", default=None)


async def _version_ids(db: AsyncSession, room: RoomExecutionContext) -> tuple[UUID, ...]:
    assignment = await db.get(RoomAssignment, room.assignment_id, populate_existing=True)
    if assignment is None or (assignment.room_id, assignment.instruction_version_id) != (
        room.room_id,
        room.instruction_version_id,
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return await assignment_file_ids(db, room, assignment=assignment)


def _digest(filename: str, content: bytes) -> bytes:
    return hashlib.sha256(filename.encode() + b"\0" + content).digest()


@asynccontextmanager
async def room_materials(
    room: RoomExecutionContext, policy: GatePolicy
) -> AsyncIterator[list[HumanMessage]]:
    files: list[tuple[UUID, bytes]] = []
    documents: list[HumanMessage] = []
    async with tenant_session(room) as db:
        versions = await _version_ids(db, room)
        if versions:
            current = await read_room_text_policy(db, room.tenant_id)
            if current.version != policy.version:
                raise GateRejected(GateReason.STALE_POLICY)
            # A resumed worker can restore its policy snapshot; the fresh read
            # supplies the process-local attestation used under the dispatch lock.
            policy = current
        for version_id in versions:
            name, content = await read_assignment_file(db, room, version_id=version_id)
            files.append((version_id, _digest(name, content)))
            # Separate header and body leave the full supported file size available
            # to the ordinary model message gate. Both have user-level authority.
            documents.extend(
                (
                    HumanMessage(content=f"User-selected reference file: {name}"),
                    HumanMessage(content=content.decode("utf-8")),
                )
            )
    token = _sending.set(_MaterialSend(room, policy, tuple(files)))
    try:
        yield documents
    finally:
        _sending.reset(token)


def with_materials(request: ModelRequest, documents: list[HumanMessage]) -> ModelRequest:
    if not documents:
        return request
    messages = list(request.messages)
    # Keep the actual question as the last user input.
    index = next(
        (i for i in reversed(range(len(messages))) if isinstance(messages[i], HumanMessage)),
        len(messages),
    )
    messages[index:index] = documents
    return request.override(messages=messages)


async def recheck_material_bytes(db: AsyncSession, room: RoomExecutionContext) -> None:
    """Check every physical send, including a fallback within the same model request."""
    pending = _sending.get()
    if pending is None:
        return
    if pending.room != room:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    for version_id, digest in pending.files:
        name, content = await read_assignment_file(db, room, version_id=version_id)
        if _digest(name, content) != digest:
            raise GateRejected(GateReason.INVALID_ADMISSION)


async def recheck_locked_materials(db: AsyncSession, room: RoomExecutionContext) -> None:
    # File revocation and message pinning serialize on the same Room lock. Recheck
    # their cheap SQL facts after taking it, without doing object I/O under lock.
    pending = _sending.get()
    if pending is None:
        # A direct/auxiliary provider outside the checked text middleware cannot
        # substitute its own prompt on an assignment that requires selected files.
        if await _version_ids(db, room):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        return
    ids = tuple(version for version, _ in pending.files)
    if pending.room != room or await _version_ids(db, room) != ids:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if not ids:
        return
    await recheck_room_policy(db, room.tenant_id, pending.policy)
    available = await db.scalars(
        select(RoomFileVersion.id).where(
            RoomFileVersion.room_id == room.room_id,
            RoomFileVersion.id.in_(ids),
            RoomFileVersion.revoked_at.is_(None),
        )
    )
    if set(available) != set(ids):
        raise GateRejected(GateReason.INVALID_ADMISSION)
