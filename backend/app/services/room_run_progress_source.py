"""Reconstruct a released Room response prefix from the fenced worker's private journal."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_egress import project_and_redact_protocol_data
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.stream_text import allows_progressive_text
from app.guardrails.pinning import admission_policy_for_run
from app.marketplace.redaction import prepare_secret_values
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent, MessageEventChunk
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.services.ag_ui_journal import read_journal_page
from app.services.conversation_history_secrets import collect_strict_history_secrets
from app.services.room_run_result_source import _Answer, _dispatched_replies, room_run_source_query


@dataclass(frozen=True, slots=True)
class RoomRunProgressSource:
    trace_id: UUID
    ordinal: int
    frame: int
    owner_generation: int
    created_at: datetime
    source_policy_version: str
    source_policy_semantic_digest: str
    body: str = field(repr=False)


async def _released_prefix(
    db: AsyncSession,
    *,
    conversation: Conversation,
    run_id: UUID,
    assignment_id: UUID,
    trace_id: UUID,
    owner_generation: int,
    policy_version: str,
    ordinal: int | None,
) -> tuple[int, str] | None:
    calls = await _dispatched_replies(db, run_id=run_id, assignment_id=assignment_id)
    if calls is None:
        return None
    answer = _Answer(run_id=run_id, calls=calls)
    after = 0
    end = ordinal
    last_delta = None
    answer_generation = None
    previous_generation = 0
    while end is None or after < end:
        page = await read_journal_page(
            db,
            conversation=conversation,
            physical_run_id=run_id,
            after=after,
            limit=min(128, end - after) if end is not None else 128,
        )
        if page.generation != str(trace_id) or page.gap or not page.entries:
            return None
        if end is None:
            # Pin one committed horizon; a fast worker may append while we read it.
            end = page.high_water
        if end > page.high_water or ordinal is None and page.trace_status != "streaming":
            return None
        for entry in page.entries:
            if entry.ordinal > end:
                break
            generation = entry.room_owner_generation
            # Only the canonical StoredProtocolEvent path projects exactly one frame.
            if (
                generation is None
                or generation < previous_generation
                or generation > owner_generation
                or len(entry.events) != 1
                or not answer.accept(entry, policy_version)
            ):
                return None
            previous_generation = generation
            event = entry.events[0]
            if event["method"] == "messages":
                data = event["data"]
                if not isinstance(data, dict):
                    return None
                if data.get("event") == "message-start":
                    last_delta = None
                    answer_generation = generation
                elif (
                    data.get("event") == "content-block-delta"
                    and generation == answer_generation == owner_generation
                ):
                    last_delta = entry.ordinal
                else:
                    # A completion is final output. Never cross a worker handover
                    # by concatenating either owner's text onto the other's prefix.
                    last_delta = None
                    answer_generation = None
            after = entry.ordinal
    if last_delta is None or (ordinal is not None and last_delta != ordinal):
        return None
    return last_delta, "".join(answer.parts)


def _redact_progress(text: str, secrets: set[str]) -> str | None:
    prepared = prepare_secret_values(secrets)
    safe = project_and_redact_protocol_data("messages", text, secret_values=prepared)
    if not isinstance(safe, str):
        return None
    # Current credentials can have rotated since the worker released this text.
    # Hold any unfinished match at the right edge, even across two stored deltas.
    end = len(safe)
    for secret in prepared:
        start = max(0, len(safe) - len(secret) + 1)
        if len(secret) > 1024:
            # For unusually long keys bound work and conservatively hold the suffix.
            end = min(end, start)
            continue
        start = safe.find(secret[0], start)
        while 0 <= start < end:
            if secret.startswith(safe[start:]):
                end = start
                break
            start = safe.find(secret[0], start + 1)
    safe = safe[:end]
    return safe if safe.strip() else None


async def load_room_run_progress_source(
    db: AsyncSession,
    *,
    run_id: UUID,
    assignment_id: UUID,
    owner_generation: int,
    trace_id: UUID | None = None,
    ordinal: int | None = None,
    frame: int | None = None,
) -> RoomRunProgressSource | None:
    """Discover active progress, or reconstruct one immutable previously released frame.

    The caller authorizes the current Room recipient and enforces today's release policy.
    """
    if type(owner_generation) is not int or owner_generation < 1:
        return None
    exact = any(value is not None for value in (trace_id, ordinal, frame))
    if exact and (
        not isinstance(trace_id, UUID)
        or type(ordinal) is not int
        or ordinal < 1
        or type(frame) is not int
        or frame != 0
    ):
        return None
    run, leg, assignment = ConversationRun, RoomAssignmentRun, RoomAssignment
    query = (
        room_run_source_query(run_id, assignment_id)
        .join(assignment, assignment.id == leg.assignment_id)
        .where(
            assignment.binding_id == leg.binding_id,
            assignment.room_id == leg.room_id,
            assignment.task_id == leg.task_id,
            run.owner_generation >= owner_generation,
        )
    )
    if not exact:
        query = query.where(
            run.owner_generation == owner_generation,
            run.owner_token.is_not(None),
            run.worker_instance_id.is_not(None),
            run.status == "running",
            run.is_active.is_(True),
            run.cancel_requested_at.is_(None),
            leg.observed_status.is_(None),
            assignment.is_current.is_(True),
            assignment.status == "running",
            assignment.hold_reason.is_(None),
            assignment.wait_reason.is_(None),
        )
    source = (await db.execute(query)).one_or_none()
    if source is None:
        return None
    conversation, metadata = source
    try:
        policy = admission_policy_for_run(metadata, conversation.tenant_id)
    except GateRejected:
        return None
    if (
        policy is None
        or policy.surface != "room_text"
        or not allows_progressive_text(policy)
        or conversation.agent_id is None
    ):
        return None
    # Genuine Room traces begin empty and append chunks. Never source progress from
    # the historical JSON prefix, reconstructed checkpoints or a retained transcript.
    trace_query = select(MessageEvent.id).where(
        MessageEvent.conversation_id == conversation.id,
        MessageEvent.assistant_msg_id == str(run_id),
        func.json_array_length(MessageEvent.events) == 0,
    )
    if exact:
        trace_query = trace_query.where(MessageEvent.id == trace_id)
    original = await db.scalar(trace_query)
    if original is None:
        return None
    released = await _released_prefix(
        db,
        conversation=conversation,
        run_id=run_id,
        assignment_id=assignment_id,
        trace_id=original,
        owner_generation=owner_generation,
        policy_version=policy.version,
        ordinal=ordinal,
    )
    if released is None:
        return None
    position, text = released
    chunk = MessageEventChunk
    timestamps = (
        await db.scalars(
            select(chunk.created_at)
            .where(
                chunk.message_event_id == original,
                chunk.assistant_msg_id == str(run_id),
                chunk.conversation_id == conversation.id,
                chunk.seq_start <= position,
                chunk.seq_end >= position,
            )
            .limit(2)
        )
    ).all()
    if len(timestamps) != 1:
        return None
    secrets = await collect_strict_history_secrets(db, conversation.agent_id, conversation.id)
    safe = _redact_progress(text, secrets)
    if safe is None:
        return None
    created = timestamps[0]
    return RoomRunProgressSource(
        original,
        position,
        0,
        owner_generation,
        created if created.tzinfo is not None else created.replace(tzinfo=UTC),
        policy.version,
        room_policy_semantic_digest(policy),
        safe,
    )
