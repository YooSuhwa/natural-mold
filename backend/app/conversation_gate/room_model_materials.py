"""Inspect selected Room file versions and bind them to a checked provider request."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator, Collection, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import UUID

from langchain.agents.middleware.types import ModelRequest
from langchain_core.exceptions import ContextOverflowError
from langchain_core.messages import HumanMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime.placed_context import current_question, in_front
from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_files import MAX_ROOM_FILE_BYTES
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


@dataclass(slots=True)
class _MaterialSend:
    room: RoomExecutionContext
    policy: GatePolicy
    files: tuple[tuple[UUID, bytes], ...]
    kept: tuple[tuple[UUID, bytes], ...] = ()
    outdated: bool = False
    """Only a kept file stopped the send. Nothing left yet, so the request can be made anew."""


_sending: ContextVar[_MaterialSend | None] = ContextVar("room_material_send", default=None)


async def _version_ids(db: AsyncSession, room: RoomExecutionContext) -> tuple[UUID, ...]:
    assignment = await db.get(RoomAssignment, room.assignment_id, populate_existing=True)
    if assignment is None or (assignment.room_id, assignment.instruction_version_id) != (
        room.room_id,
        room.instruction_version_id,
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return await assignment_file_ids(db, room, assignment=assignment)


async def _sizes(
    db: AsyncSession, room: RoomExecutionContext, turns: Sequence[tuple[str, frozenset[UUID]]]
) -> dict[UUID, int]:
    chosen = frozenset().union(*(files for _, files in turns))
    if not chosen:
        return {}
    file = RoomFileVersion
    rows = await db.execute(
        select(file.id, file.byte_size).where(file.room_id == room.room_id, file.id.in_(chosen))
    )
    return dict(rows.tuples().all())


def _other_rules(current: GatePolicy, pinned: GatePolicy) -> bool:
    """A change of other company settings leaves the files where they are."""
    from app.conversation_gate.room_delivery import room_policy_semantic_digest

    return room_policy_semantic_digest(current) != room_policy_semantic_digest(pinned)


def _digest(filename: str, content: bytes) -> bytes:
    return hashlib.sha256(filename.encode() + b"\0" + content).digest()


def _kept_bytes(request: ModelRequest) -> int:
    """What the files that only earlier turns chose may add to ``request``, all together: a file
    of the largest size, or a quarter of what the model takes at two characters a token."""
    from app.agent_runtime.moldy_budget import cap

    try:
        return min(MAX_ROOM_FILE_BYTES, cap(request) // 2)
    except ContextOverflowError:
        return 0


def _first_sent(
    turns: Iterable[tuple[str | None, Collection[UUID]]], sizes: Mapping[UUID, int], limit: int
) -> dict[UUID, str | None]:
    """The files that the last of ``turns`` sends, each with the question it goes in front of.

    A file stays where it was first sent. Once those that a turn does not need itself exceed
    ``limit``, the oldest leave until half of it is free. This depends on the turns so far alone,
    so the requests after that start the same until the limit is reached again.
    """
    placed: dict[UUID, str | None] = {}
    for question_id, chosen in turns:
        placed |= {file: question_id for file in sorted(chosen) if file not in placed}
        spare = [file for file in placed if file not in chosen]
        total = sum(sizes[file] for file in spare)
        most = limit
        for file in spare:
            if total <= most:
                break
            total -= sizes[file]
            del placed[file]
            most = limit // 2
    return placed


def _has_room(request: ModelRequest, materials: Sequence[Material]) -> bool:
    """Whether the model takes the request with room to spare, the kept files included."""
    from app.agent_runtime.moldy_budget import calculate, cap, estimate

    documents = [document for item in materials for document in item.documents]
    whole = request.override(messages=[*request.messages, *documents])
    try:
        return not calculate(estimate(whole), cap(whole))
    except ContextOverflowError:
        return False


@asynccontextmanager
async def room_materials(
    room: RoomExecutionContext, policy: GatePolicy, request: ModelRequest
) -> AsyncIterator[list[Material]]:
    files: dict[bool, list[tuple[UUID, bytes]]] = {True: [], False: []}
    materials: list[Material] = []
    async with tenant_session(room) as db:
        versions = await _version_ids(db, room)
        asked = {message.id for message in request.messages}
        turns = [turn for turn in await earlier_turn_files(db, room) if turn[0] in asked]
        sizes = await _sizes(db, room, turns)
        placed = _first_sent([*turns, (None, versions)], sizes, _kept_bytes(request))
        if placed:
            current = await read_room_text_policy(db, room.tenant_id)
            if _other_rules(current, policy):
                raise GateRejected(GateReason.STALE_POLICY)
            policy = current
        for version_id in sorted(placed):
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
            materials.append(Material(placed[version_id], documents, selected))
    if files[False] and not _has_room(request, materials):
        files[False] = []
        materials = [item for item in materials if item.selected]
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
    question = current_question(request)
    if question is None:
        return request.override(messages=[*in_front(request.messages, placed), *chosen_now])
    placed[question] = [*placed.get(question, ()), *chosen_now]
    return request.override(messages=in_front(request.messages, placed))


def kept_file_stopped_it() -> bool:
    """Whether the last send was stopped only because of a file that an earlier turn chose."""
    pending = _sending.get()
    return pending is not None and pending.outdated


async def recheck_material_bytes(db: AsyncSession, room: RoomExecutionContext) -> None:
    """Check every physical send, including a fallback within the same model request."""
    pending = _sending.get()
    if pending is None:
        return
    if pending.room != room:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    for version_id, digest in (*pending.files, *pending.kept):
        kept = (version_id, digest) in pending.kept
        try:
            name, content = await read_assignment_file(db, room, version_id=version_id)
        except AppError as error:
            pending.outdated = kept and error.status in (403, 404)
            raise
        if _digest(name, content) != digest:
            pending.outdated = kept
            raise GateRejected(GateReason.INVALID_ADMISSION)


async def recheck_locked_materials(db: AsyncSession, room: RoomExecutionContext) -> None:
    pending = _sending.get()
    if pending is None:
        if await _version_ids(db, room):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        return
    needed = tuple(version for version, _ in pending.files)
    if pending.room != room or await _version_ids(db, room) != needed:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    ids = (*needed, *(version for version, _ in pending.kept))
    if not ids:
        return
    try:
        await recheck_room_policy(db, room.tenant_id, pending.policy)
    except GateRejected:
        pending.outdated = not needed
        raise
    available = await db.scalars(
        select(RoomFileVersion.id).where(
            RoomFileVersion.room_id == room.room_id,
            RoomFileVersion.id.in_(ids),
            RoomFileVersion.revoked_at.is_(None),
        )
    )
    if missing := {*ids}.difference(available):
        pending.outdated = missing.isdisjoint(needed)
        raise GateRejected(GateReason.INVALID_ADMISSION)
