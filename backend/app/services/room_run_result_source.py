"""Read a complete Room worker answer from the owning physical run's checked journal."""

from collections import deque
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_egress import project_and_redact_protocol_data
from app.authz.org_context import OrgContext
from app.authz.room_physical_source import matches_room_source
from app.conversation_gate.decisions import GateRejected
from app.guardrails.pinning import admission_policy_for_run
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.room_supplement import RoomSupplement
from app.models.room_work import RoomRequest
from app.models.room_work_execution import RoomAssignmentRun, RoomExecutionBinding
from app.services.ag_ui_journal import JournalEntry, read_journal_page
from app.services.conversation_history_secrets import collect_strict_history_secrets
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES
from app.services.room_plan_result import PlanTrace

_USAGE_FIELDS = frozenset({"metadata", "response_metadata", "usage_metadata"})


@dataclass(frozen=True, slots=True)
class RoomRunResultSource:
    trace_id: UUID
    ordinal: int
    frame: int
    body: str = field(repr=False)
    requires_review: bool = False


@dataclass(slots=True)
class _Answer:
    """Keep only the last complete answer of the physical run's proven provider calls.

    A blank answer that was asked for again stays in the journal. It needs no proof, because it
    cannot be the result, and the answer that replaced it can still be the first one.
    """

    run_id: UUID | None = None
    calls: deque[tuple[UUID, str]] = field(default_factory=deque, repr=False)
    seen: set[str] = field(default_factory=set, repr=False)
    identity: str | None = None
    parts: list[str] = field(default_factory=list, repr=False)
    size: int = 0
    ordinal: int = 0
    frame: int = 0
    completed: bool = False
    answered: bool = False
    unproven: bool = False

    def add(self, value: object) -> bool:
        if not isinstance(value, str) or len(value) > MAX_QUEUE_INPUT_BYTES:
            return False
        if value.strip():
            if self.unproven:
                return False
            self.answered = True
        try:
            self.size += len(value.encode())
        except UnicodeEncodeError:
            return False
        if self.size > MAX_QUEUE_INPUT_BYTES:
            return False
        if value:
            self.parts.append(value)
        return True

    def begin(self, identity: str) -> bool:
        if identity in self.seen:
            return False
        matched = False
        if self.calls and self.run_id is not None:
            from app.conversation_gate.room_model_supplements import supplement_reply_digest

            call, expected = self.calls[0]
            if supplement_reply_digest(self.run_id, call, identity) == expected:
                self.calls.popleft()
                matched = True
        self.unproven = self.answered and not matched
        self.answered = self.answered or matched
        self.seen.add(identity)
        self.identity = identity
        self.parts.clear()
        self.size = self.ordinal = self.frame = 0
        return True

    def message(self, data: dict[str, Any], ordinal: int, frame: int) -> bool:
        identity = data.get("id")
        if not isinstance(identity, str) or not 0 < len(identity) <= 200:
            return False
        keys = data.keys() - _USAGE_FIELDS
        if self.identity is None or self.ordinal:
            if not self.begin(identity):
                return False
            if keys == {"event", "role", "id"}:
                return data["event"] == "message-start" and data["role"] == "ai"
            if keys != {"type", "id", "content"} or data["type"] != "ai":
                return False
            if not self.add(data["content"]):
                return False
        elif identity != self.identity:
            return False
        elif keys == {"event", "id", "index", "delta"}:
            delta = data["delta"]
            return (
                data["event"] == "content-block-delta"
                and type(data["index"]) is int
                and data["index"] == 0
                and isinstance(delta, dict)
                and delta.keys() == {"type", "text"}
                and delta["type"] == "text-delta"
                and self.add(delta["text"])
            )
        elif keys != {"event", "id"} or data["event"] != "message-finish":
            return False
        self.ordinal, self.frame = ordinal, frame
        return True

    def accept(self, entry: JournalEntry, policy_version: str) -> bool:
        if entry.conversation_gate_version != policy_version:
            return False
        for frame, event in enumerate(entry.events):
            method, data = event["method"], event["data"]
            if event["namespace"] or event["checkpoint_ns"] or not isinstance(data, dict):
                return False
            if self.completed:
                return False
            if method == "messages":
                if not self.message(data, entry.ordinal, frame):
                    return False
            elif method == "lifecycle":
                if data.get("event") == "completed" and self.ordinal and not self.calls:
                    self.completed = True
                elif data.get("event") not in ("started", "running"):
                    return False
            elif method == "custom" and data.get("name") == "usage":
                continue
            elif method not in ("values", "updates"):
                return False
        return True


async def _dispatched_replies(
    db: AsyncSession, *, run_id: UUID, assignment_id: UUID
) -> deque[tuple[UUID, str]] | None:
    row = RoomSupplement
    batches: dict[UUID, str] = {}
    previous = None
    for call, digest in await db.execute(
        select(row.dispatched_model_call_id, row.confirmed_reply_digest)
        .where(row.assignment_id == assignment_id, row.dispatched_run_id == run_id)
        .order_by(row.sequence_no)
    ):
        if call is None or digest is None:
            return None
        if call in batches and (call != previous or batches[call] != digest):
            return None
        batches[call] = digest
        previous = call
    return deque(batches.items())


def room_run_source_query(
    run_id: UUID, assignment_id: UUID
) -> Select[tuple[Conversation, dict[str, Any] | None]]:
    """Bind the physical owner across the Room leg, its private chat and the execution binding."""
    link, bound, run, chat = RoomAssignmentRun, RoomExecutionBinding, ConversationRun, Conversation
    return (
        select(chat, run.metadata_json)
        .select_from(link)
        .join(RoomRequest, RoomRequest.id == link.request_id)
        .join(bound, bound.id == link.binding_id)
        .join(run, run.id == link.run_id)
        .join(chat, chat.id == run.conversation_id)
        .where(
            link.assignment_id == assignment_id,
            link.run_id == run_id,
            link.conversation_id == chat.id,
            bound.conversation_id == chat.id,
            bound.room_id == link.room_id,
            RoomRequest.room_id == link.room_id,
            bound.task_id == link.task_id,
            bound.request_id == link.request_id,
            bound.requester_user_id == chat.user_id,
            bound.agent_id == chat.agent_id,
            run.agent_id == chat.agent_id,
            run.user_id == chat.user_id,
            *(row.org_id == chat.org_id for row in (link, bound, run)),
            *(row.tenant_id == chat.tenant_id for row in (link, bound, run)),
            chat.source == ROOM_SOURCE,
            chat.agent_lifecycle_state == "active",
            matches_room_source(),
        )
    )


async def load_room_run_result_source(
    db: AsyncSession, *, run_id: UUID, assignment_id: UUID, actor: OrgContext | None = None
) -> RoomRunResultSource | None:
    """Return only the exact completed Room run's final, owner-redacted assistant text.

    The caller authorizes the result recipient and applies today's Room output policy.
    """
    source = (
        await db.execute(
            room_run_source_query(run_id, assignment_id).where(
                ConversationRun.status == "completed", ConversationRun.is_active.is_(False)
            )
        )
    ).one_or_none()
    if source is None:
        return None
    conversation, metadata = source
    try:
        policy = admission_policy_for_run(metadata, conversation.tenant_id)
    except GateRejected:
        return None
    if policy is None or policy.surface != "room_text" or conversation.agent_id is None:
        return None

    calls = await _dispatched_replies(db, run_id=run_id, assignment_id=assignment_id)
    if calls is None:
        return None
    answer = _Answer(run_id=run_id, calls=calls)
    direct = True
    plan = PlanTrace() if actor is not None and not calls else None
    after = 0
    generation = None
    horizon = None
    version = policy.version
    while True:
        page = await read_journal_page(
            db, conversation=conversation, physical_run_id=run_id, after=after
        )
        if (
            page.gap
            or not page.generation
            or (generation is not None and page.generation != generation)
            or (horizon is not None and page.high_water != horizon)
            or page.trace_status != "completed"
            or not page.entries
        ):
            return None
        for entry in page.entries:
            direct = direct and answer.accept(entry, version)
            if plan is not None and not plan.accept(entry, version):
                plan = None
            if not direct and plan is None:
                return None
        generation, horizon = page.generation, page.high_water
        after = page.entries[-1].ordinal
        if not page.has_more:
            break
    review = False
    if direct and answer.completed:
        text = "".join(answer.parts)
        ordinal, frame = answer.ordinal, answer.frame
    elif plan is not None and actor is not None:
        turn = await plan.verified_turn(db, actor, conversation, run_id)
        if turn is None:
            return None
        text, ordinal, frame = turn.text, turn.ordinal, turn.frame
        review = turn.call is not None
    else:
        return None
    if not text.strip():
        return None
    secrets = await collect_strict_history_secrets(db, conversation.agent_id, conversation.id)
    safe = project_and_redact_protocol_data("messages", text, secret_values=secrets)
    if not isinstance(safe, str) or not safe.strip():
        return None
    return RoomRunResultSource(UUID(generation), ordinal, frame, safe, requires_review=review)
