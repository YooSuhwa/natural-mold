"""Read-only public chat streams backed by short, scoped durable-journal reads."""

from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Any

import anyio
import meteorjson
from anyio.lowlevel import checkpoint_if_cancelled
from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.ag_ui_v1_activities import is_file_event
from app.authz.org_context import OrgContext
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.history_ids import saved_input_uuid
from app.conversation_gate.ingress import inspect_public_run_id
from app.conversation_gate.policy import current_web_content_policy
from app.database import tenant_session
from app.exceptions import AppError
from app.jobs import wake
from app.models.conversation import Conversation
from app.services import conversation_stream_service
from app.services.ag_ui_attachment_access import readable_artifact_versions
from app.services.ag_ui_journal import JournalPage, read_journal_page
from app.services.ag_ui_read_access import require_read_conversation, require_read_run
from app.services.ag_ui_read_cursor import CursorPosition, InvalidReadCursor, parse_cursor
from app.services.ag_ui_read_pending import CurrentReadInterrupts, current_read_interrupts
from app.services.ag_ui_read_projection import CommittedFrame, CommittedProjection, FrameBatch
from app.services.ag_ui_read_target import ReadTarget, resolve_read_target, snapshot_required
from app.services.ag_ui_read_wake import committed_run_changed
from app.services.ag_ui_tool_continuations import ContinuationCache
from app.services.chat.secrets import collect_conversation_secret_values


@dataclass(frozen=True, slots=True)
class ReadRequest:
    request: Request
    context: OrgContext
    conversation_id: uuid.UUID
    public_id: str


async def _limit_disconnected_read(scope: anyio.CancelScope, deadline: asyncio.Timeout) -> None:
    """Cancel a slow query once, leaving asyncpg free to invalidate the connection."""
    try:
        await anyio.sleep_forever()
    finally:
        if not scope.cancel_called:
            deadline.reschedule(asyncio.get_running_loop().time() + 0.25)


class _Reader:
    def __init__(self, source: ReadRequest) -> None:
        self.source = source
        self.projection: CommittedProjection | None = None
        self.target: ReadTarget | None = None
        self.secrets: tuple[str, ...] = ()
        self.continuation_cache = ContinuationCache()
        self.checked_at = 0.0
        self.pending = CurrentReadInterrupts()
        self.trace_status: str | None = None
        self.start_position: CursorPosition | None = None
        self.branch_checkpoint: str | None = None

    @asynccontextmanager
    async def _read_session(self) -> AsyncIterator[AsyncSession]:
        await checkpoint_if_cancelled()
        try:
            async with anyio.create_task_group() as watcher:
                with anyio.CancelScope(shield=True):
                    async with (
                        tenant_session(
                            self.source.context, maker=conversation_stream_service.async_session
                        ) as db,
                        asyncio.timeout(None) as deadline,
                    ):
                        watcher.start_soon(_limit_disconnected_read, watcher.cancel_scope, deadline)
                        try:
                            yield db
                        finally:
                            watcher.cancel_scope.cancel()
        except BaseExceptionGroup as group:
            if len(group.exceptions) == 1:
                await checkpoint_if_cancelled()
                raise group.exceptions[0] from None
            raise
        await checkpoint_if_cancelled()

    async def _can_continue(
        self, db: AsyncSession, conversation: Conversation, target: ReadTarget
    ) -> bool:
        previous = self.target
        if previous is None or previous.run is None or target.run is None:
            return False
        before, after = previous.visibility, target.visibility
        if (
            previous.run.id != target.run.id
            or previous.public_id != target.public_id
            or previous.version != target.version
            or previous.scope.output_policy_version != target.scope.output_policy_version
            or previous.parent_public_id != target.parent_public_id
            or not set(previous.tool_continuations) <= set(target.tool_continuations)
            or (before.allow_legacy_details and not after.allow_legacy_details)
            or not before.tool_call_ids <= after.tool_call_ids
            or not before.namespaces <= after.namespaces
            or not before.bindings <= after.bindings
            or not before.historical_bindings <= after.historical_bindings
            or not previous.artifacts <= target.artifacts
            or not previous.widget_bindings <= target.widget_bindings
        ):
            return False
        if previous.scope.branch_key == target.scope.branch_key:
            return True
        from app.services.ag_ui_read_branch import accepts_fork_handoff

        return await accepts_fork_handoff(db, conversation, self.source.context, target.run)

    async def _refresh_projection(
        self,
        db: AsyncSession,
        conversation: Conversation,
        target: ReadTarget,
        secrets: tuple[str, ...],
    ) -> list[CommittedFrame]:
        old = self.projection
        if (
            old is None
            or target.run is None
            or not await self._can_continue(db, conversation, target)
        ):
            raise snapshot_required()
        fresh = CommittedProjection(target, secrets)
        if not old.frame_count and not old.source_ordinal:
            self.projection = fresh
            return []
        digest = hashlib.sha256()
        compared = 0
        extra: list[CommittedFrame] = []
        while True:
            remaining = old.source_ordinal - fresh.source_ordinal
            if remaining:
                page = await read_journal_page(
                    db,
                    conversation=conversation,
                    physical_run_id=target.run.id,
                    after=fresh.source_ordinal,
                    limit=min(128, remaining),
                    secret_values=secrets,
                )
                if not page.entries or page.generation != old.generation:
                    raise snapshot_required()
            else:
                page = JournalPage(old.generation, (), True, False, None)
            batch = await fresh.fold(target, replace(page, has_more=True), CurrentReadInterrupts())
            for frame in batch.frames:
                if compared < old.frame_count:
                    compared += 1
                    digest.update(frame.prefix_record())
                else:
                    extra.append(frame)
                    if len(extra) > 256:
                        raise snapshot_required()
            if fresh.source_ordinal == old.source_ordinal:
                break
        if compared != old.frame_count or digest.digest() != old.prefix_digest.digest():
            raise snapshot_required()
        self.projection = fresh
        return extra

    async def check_delivery(self, frame: CommittedFrame | None = None) -> None:
        protected_frame = (
            frame is None
            or "subagentRunId" in frame.event
            or frame.event["type"].startswith(("TOOL_", "SUBAGENT_", "ACTIVITY_", "STATE_"))
            or frame.kind == "terminal"
            or (self.target is not None and (self.target.delegated or self.target.web_conversation))
        )
        if not protected_frame and time.monotonic() - self.checked_at < 1:
            return
        source = self.source
        async with self._read_session() as db:
            conversation = await require_read_conversation(
                db,
                request=source.request,
                context=source.context,
                conversation_id=source.conversation_id,
            )
            if (
                frame is not None
                and frame.event["type"].startswith("TEXT_MESSAGE_")
                and "subagentRunId" not in frame.event
                and self.target is not None
                and self.target.web_conversation
                and self.target.output_policy is None
                and self.target.run is not None
                and conversation.source in {"ui", "draft"}
                and conversation.active_branch_checkpoint_id == self.branch_checkpoint
                and await current_web_content_policy(db, source.context.tenant_id) is None
            ):
                await require_read_run(
                    db,
                    conversation=conversation,
                    context=source.context,
                    run_id=self.target.run.id,
                    team=self.continuation_cache.team,
                )
                return
            current = await resolve_read_target(
                db,
                conversation,
                source.context,
                source.public_id,
                continuation_cache=self.continuation_cache,
            )
            if (
                frame is None
                and self.target is not None
                and self.target.run is None
                and current.run is not None
                and current.input_id is not None
                and self.target.input_id == current.input_id
                and self.projection is not None
                and self.projection.frame_count == 0
                and self.target.scope.branch_key == current.scope.branch_key
                and self.target.scope.output_policy_version == current.scope.output_policy_version
            ):
                return
            if self.target is None or (
                current.scope != self.target.scope
                and (
                    (
                        current.scope.output_policy_version is not None
                        and (
                            current.output_policy is None
                            or current.output_policy.surface != "web_chat"
                        )
                    )
                    or not await self._can_continue(db, conversation, current)
                )
            ):
                raise snapshot_required()
            if (
                (frame is None or frame.kind == "terminal")
                and current.run is not None
                and current.run.status == "interrupted"
                and await current_read_interrupts(db, conversation, source.context, current)
                != self.pending
            ):
                raise snapshot_required()
            self.checked_at = time.monotonic()

    async def poll(self, *, after: str | None = None) -> FrameBatch:
        source = self.source
        async with self._read_session() as db:
            conversation = await require_read_conversation(
                db,
                request=source.request,
                context=source.context,
                conversation_id=source.conversation_id,
            )
            target = await resolve_read_target(
                db,
                conversation,
                source.context,
                source.public_id,
                continuation_cache=self.continuation_cache,
            )
            if after is not None:
                try:
                    self.start_position = parse_cursor(after, target.scope)
                except InvalidReadCursor as exc:
                    raise snapshot_required() from exc
            extra: list[CommittedFrame] = []
            if (
                self.target is not None
                and self.target.scope.output_policy_version != target.scope.output_policy_version
            ):
                raise snapshot_required()
            initial = self.projection is None or (
                self.target is not None and self.target.run is None and target.run is not None
            )
            if initial or (self.projection is not None and self.projection.scope != target.scope):
                self.secrets = tuple(
                    await collect_conversation_secret_values(db, conversation, source.context)
                )
                if initial:
                    self.projection = CommittedProjection(target, self.secrets)
                else:
                    extra = await self._refresh_projection(db, conversation, target, self.secrets)
            if self.projection is None:
                raise snapshot_required()
            self.target = target
            self.branch_checkpoint = conversation.active_branch_checkpoint_id
            page = None
            pending = CurrentReadInterrupts()
            if target.run is not None:
                page = await read_journal_page(
                    db,
                    conversation=conversation,
                    physical_run_id=target.run.id,
                    after=self.projection.source_ordinal,
                    limit=32,
                    secret_values=self.secrets,
                )
                if any(is_file_event(e) for item in page.entries for e in item.events):
                    grants = await readable_artifact_versions(
                        db,
                        context=source.context,
                        conversation_id=conversation.id,
                        run_id=target.run.id,
                    )
                    if grants != target.artifacts:
                        if after is not None or not target.artifacts <= grants:
                            raise snapshot_required()
                        return FrameBatch(extra, True, False)
                if not page.has_more or target.run.status == "interrupted":
                    pending = await current_read_interrupts(
                        db, conversation, source.context, target
                    )
            self.trace_status = page.trace_status if page else None
            self.pending = pending
            batch = await self.projection.fold(target, page, pending)
            self.checked_at = time.monotonic()
            return FrameBatch(extra + batch.frames, batch.more, batch.terminal) if extra else batch

    async def wait_for_change(self, delay: float) -> None:
        target, projection = self.target, self.projection
        interval = 0.15
        if target is None or target.run is None or projection is None:
            await asyncio.sleep(min(delay, 0.25))
            return
        loop = asyncio.get_running_loop()
        until = loop.time() + delay
        with wake.Waiter(target.run.conversation_id, target.run.id) as woken:
            while (remaining := until - loop.time()) > 0:
                async with self._read_session() as db:
                    if await committed_run_changed(
                        db,
                        self.source.context,
                        target.run,
                        projection.generation,
                        projection.source_ordinal,
                        self.trace_status,
                    ):
                        return
                await woken.wait(min(remaining, wake.poll_seconds(interval, 1.0)))


def _sse(frame: CommittedFrame) -> bytes:
    return (
        b"id: " + frame.id.encode("ascii") + b"\ndata: " + meteorjson.dumps(frame.event) + b"\n\n"
    )


def _end_read(code: str) -> bytes:
    payload = {
        "type": "RUN_ERROR",
        "code": code,
        "message": "Reload the authorized chat snapshot.",
        "metadata": {"moldy": {"readInterrupted": True}},
    }
    return b"data: " + meteorjson.dumps(payload) + b"\n\n"


def _headers(target: ReadTarget) -> dict[str, str]:
    headers = {
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no",
        "X-Stream-Protocol": "ag-ui/1.0",
    }
    if (
        target.public_id.isascii()
        and target.public_id.isprintable()
        and target.public_id == target.public_id.strip()
    ):
        headers["X-Run-Id"] = target.public_id
    if target.run is not None:
        headers["X-Moldy-Run-Id"] = str(target.run.id)
    if target.scope.output_policy_version is not None:
        headers["X-Moldy-Output-Policy-Version"] = target.scope.output_policy_version
    if target.input_id is not None:
        headers["X-Moldy-Input-Id"] = str(target.input_id)
    if target.input_status is not None:
        headers["X-Moldy-Input-Status"] = target.input_status
    if target.position is not None:
        headers["X-Moldy-Input-Position"] = str(target.position)
    if target.revision is not None:
        headers["X-Moldy-Input-Revision"] = str(target.revision)
    return headers


async def _stream(reader: _Reader, batch: FrameBatch) -> AsyncIterator[bytes]:
    delay, last_heartbeat = 0.10, 0.0
    while True:
        try:
            for frame in batch.frames:
                await reader.check_delivery(frame)
                yield _sse(frame)
            if batch.terminal:
                return
            if not batch.more:
                if time.monotonic() - last_heartbeat >= 10:
                    yield b": connected\n\n"
                    last_heartbeat = time.monotonic()
                await reader.wait_for_change(delay)
            if await reader.source.request.is_disconnected():
                return
            batch = await reader.poll()
        except (HTTPException, AppError) as exc:
            code = "AG_UI_READ_DENIED"
            if isinstance(exc, GateRejected) or (
                isinstance(exc, AppError)
                and exc.code in {"AG_UI_SNAPSHOT_REQUIRED", "CONVERSATION_KEYS_UNAVAILABLE"}
            ):
                code = exc.code
            yield _end_read(code)
            return
        delay = 0.10 if batch.frames else min(1.0, delay * 1.5)


async def ag_ui_run_response(
    request: Request,
    context: OrgContext,
    conversation_id: uuid.UUID,
    public_run_id: str,
    *,
    after: str | None = None,
) -> StreamingResponse:
    reader = _Reader(ReadRequest(request, context, conversation_id, public_run_id))
    first = await reader.poll(after=after)
    if reader.start_position is not None:
        cursor = reader.start_position
        current = first
        while not any(frame.matches(cursor) for frame in current.frames):
            if not current.more:
                raise snapshot_required()
            current = await reader.poll()
        if current is not first:
            reader = _Reader(reader.source)
            first = await reader.poll(after=after)
    if reader.target is None:
        raise snapshot_required()
    if reader.target.web_conversation:
        policy = reader.target.output_policy
        if (
            policy is not None
            and (reader.target.run is None or public_run_id != str(reader.target.run.id))
            and not saved_input_uuid(policy, public_run_id)
        ):
            await inspect_public_run_id(policy, public_run_id, direction="egress")
        await reader.check_delivery()
    return StreamingResponse(
        _stream(reader, first), media_type="text/event-stream", headers=_headers(reader.target)
    )


async def read_frame_page(
    request: Request,
    context: OrgContext,
    conversation_id: uuid.UUID,
    public_run_id: str,
    *,
    after: str | None,
    limit: int,
) -> dict[str, Any]:
    reader = _Reader(ReadRequest(request, context, conversation_id, public_run_id))
    batch = await reader.poll(after=after)
    position = reader.start_position
    found = position is None
    frames: list[dict[str, Any]] = []
    while True:
        for frame in batch.frames:
            if not found and position is not None:
                if frame.matches(position):
                    found = True
                elif frame.ordinal > position.ordinal:
                    raise snapshot_required()
                continue
            if len(frames) == limit:
                await reader.check_delivery()
                return {
                    "frames": frames,
                    "cursor": frames[-1]["id"],
                    "hasMore": True,
                    "terminal": False,
                }
            frames.append({"id": frame.id, "event": frame.event})
        if not batch.more:
            if not found:
                raise snapshot_required()
            await reader.check_delivery()
            return {
                "frames": frames,
                "cursor": frames[-1]["id"] if frames else after,
                "hasMore": False,
                "terminal": batch.terminal,
            }
        batch = await reader.poll()
