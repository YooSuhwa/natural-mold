"""Inspect selected Room file versions and bind them to a checked provider request."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import UUID

from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import HumanMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime.placed_context import in_front, latest_question
from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_text import read_room_text_policy, recheck_room_policy
from app.database import tenant_session
from app.exceptions import AppError
from app.models.room import RoomFileVersion
from app.models.room_work import RoomAssignment
from app.services.room_file_materials import (
    assignment_file_ids,
    earlier_turn_files,
    read_assignment_file,
)


@dataclass(frozen=True, slots=True)
class Material:
    """A file of this turn, or one that an earlier turn of the chat sent and this one keeps."""

    question_id: str | None
    """The question it was first sent with. ``None`` is the question of this turn."""
    documents: list[HumanMessage]
    selected: bool
    """This turn needs it. One that is only kept is left out once it may not be read."""


@dataclass(frozen=True, slots=True)
class _MaterialSend:
    room: RoomExecutionContext
    policy: GatePolicy
    files: tuple[tuple[UUID, bytes], ...]
    kept: tuple[tuple[UUID, bytes], ...] = ()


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
    room: RoomExecutionContext, policy: GatePolicy, asked: Collection[str | None]
) -> AsyncIterator[list[Material]]:
    """``asked`` holds the ids of the messages that the request carries."""
    files: dict[bool, list[tuple[UUID, bytes]]] = {True: [], False: []}
    materials: list[Material] = []
    async with tenant_session(room) as db:
        versions = await _version_ids(db, room)
        first: dict[UUID, str] = {}
        for question_id, chosen in await earlier_turn_files(db, room):
            if question_id in asked:
                first = dict.fromkeys(chosen, question_id) | first
        if versions or first:
            current = await read_room_text_policy(db, room.tenant_id)
            if current.version == policy.version:
                policy = current
            elif versions:
                raise GateRejected(GateReason.STALE_POLICY)
            else:
                first = {}
        for version_id in sorted({*versions, *first}):
            selected = version_id in versions
            try:
                name, content = await read_assignment_file(db, room, version_id=version_id)
            except AppError as error:
                if selected or error.status not in (403, 404):
                    raise
                continue
            files[selected].append((version_id, _digest(name, content)))
            documents = [
                HumanMessage(content=f"User-selected reference file: {name}"),
                HumanMessage(content=content.decode("utf-8")),
            ]
            materials.append(Material(first.get(version_id), documents, selected))
    token = _sending.set(_MaterialSend(room, policy, tuple(files[True]), tuple(files[False])))
    try:
        yield materials
    finally:
        _sending.reset(token)


def with_materials(
    request: ModelRequest, documents: Mapping[str | None, Sequence[HumanMessage]]
) -> ModelRequest:
    """Each group in front of its question, the one of ``None`` in front of the current one."""
    placed = dict(documents)
    chosen_now = placed.pop(None, ())
    question = latest_question(request.messages)
    if question is None:
        return request.override(messages=[*in_front(request.messages, placed), *chosen_now])
    placed[question] = [*placed.get(question, ()), *chosen_now]
    return request.override(messages=in_front(request.messages, placed))


async def recheck_material_bytes(db: AsyncSession, room: RoomExecutionContext) -> None:
    """Check every physical send, including a fallback within the same model request."""
    pending = _sending.get()
    if pending is None:
        return
    if pending.room != room:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    for version_id, digest in (*pending.files, *pending.kept):
        name, content = await read_assignment_file(db, room, version_id=version_id)
        if _digest(name, content) != digest:
            raise GateRejected(GateReason.INVALID_ADMISSION)


async def recheck_locked_materials(db: AsyncSession, room: RoomExecutionContext) -> None:
    pending = _sending.get()
    if pending is None:
        if await _version_ids(db, room):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        return
    ids = tuple(version for version, _ in pending.files)
    if pending.room != room or await _version_ids(db, room) != ids:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    ids = (*ids, *(version for version, _ in pending.kept))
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
