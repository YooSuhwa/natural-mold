"""The one way input reaches a conversation.

What the user types, what the user tells a working run, a subagent's result, a parent's
follow-up and another conversation's request or reply are all recorded here. Whoever
records an input never runs the agent:

* an idle conversation, or one whose last run failed, gets a next-run input; the queue
  dispatch starts the run after the caller's commit;
* a working run takes an agent's input at its next model call;
* a run that waits for the user's decision keeps it until that decision resumes the run.

The two tables keep their own contracts (``conversation_run_inputs`` for the input that
starts a run, ``conversation_run_steers`` for what a run is given while it works); this
module chooses between them and reads them as one list.

Every writer flushes into the caller's transaction, so a sender's own terminal state and
the input it leaves commit together.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, Literal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_input_scope import owned_input_predicate
from app.authz.conversation_scope import load_private_conversation
from app.authz.org_context import OrgContext
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import Admitted, admit_input, require_admitted
from app.conversation_gate.policy import GateScope, current_web_ingress_policy
from app.conversation_gate.runtime_ids import new_inbox_id
from app.conversation_runs.labels import render
from app.conversation_runs.sources import (
    AGENT_SOURCES,
    PARENT_INSTRUCTION,
    SUBAGENT_RESULT,
    USER_STEER,
    AgentSource,
    WebInputPath,
)
from app.exceptions import AppError
from app.guardrails.pinning import (
    ADMISSION_METADATA_KEY,
    mark_unpinned_input,
    pin_admission_guardrails,
)
from app.models.conversation import INDEPENDENT_JOB_SOURCE, ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.independent_chat_job import IndependentChatJob
from app.schemas.chat_resource_context import ChatResourceContextRequest
from app.services.conversation_run_queue_mutations import COMMAND_SOURCES, lock_owned_conversation
from app.services.conversation_run_queue_payload import JsonValue, input_preview
from app.services.conversation_run_queue_persistence import (
    InputSender,
    enqueue_input_with_result,
    persist_direct_input,
)

if TYPE_CHECKING:
    from app.conversation_gate.web_changes import CheckedChange
    from app.services.room_work_resume import RoomResumeInput
    from app.services.steer_inputs import SteerExtras

_DELIVERY: Final = uuid.UUID("5d3a2c1e-9d0b-4c58-9a51-1f6f2d0c7a10")
Placement = Literal["started", "next_run", "running", "held"]


class InboxClosed(AppError):
    """Agent input is not accepted on this installation yet."""

    def __init__(self) -> None:
        super().__init__(
            "INBOX_AGENT_SOURCES_DISABLED", "에이전트가 보내는 입력을 받지 않는 설치입니다", 409
        )


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Conversation not found")


@dataclass(frozen=True, slots=True)
class UserMessage:
    """What the user typed for the conversation's next run."""

    conversation_id: uuid.UUID
    context: OrgContext
    client_request_id: str
    input_payload: dict[str, JsonValue]
    attachment_ids: list[uuid.UUID]
    checkpoint_id: str | None = None
    priority: int = 0
    input_id: uuid.UUID | None = None
    gate_path: WebInputPath = "web_ingress"
    position: int | None = None


@dataclass(frozen=True, slots=True)
class StartedInput:
    """The input of a run that was accepted together with it.

    A direct send, an edit, a regeneration, an interrupt answer and the first instruction
    of independent work create their run in the transaction that accepts them; the input
    is stored already bound to that run.
    """

    run: ConversationRun
    context: OrgContext
    client_request_id: str
    input_payload: dict[str, JsonValue]
    attachment_ids: list[uuid.UUID]
    source: str = "chat"
    checkpoint_id: str | None = None
    sender: InputSender | None = None


@dataclass(frozen=True, slots=True)
class UserSteer:
    """What the user tells the run that is working now."""

    conversation_id: uuid.UUID
    run_id: uuid.UUID
    context: OrgContext
    client_request_id: uuid.UUID
    text: str
    queue_if_completed: bool = False
    check_current_policy: bool = False
    attachment_ids: tuple[uuid.UUID, ...] = ()
    resources: ChatResourceContextRequest | None = None
    queued_extras: SteerExtras | None = None
    change_binding: str | None = None


@dataclass(frozen=True, slots=True)
class AgentInput:
    """What an agent leaves for a conversation of the same user.

    ``context`` is the target conversation's owner. ``delivery_key`` names this delivery
    for its source: the same key is recorded once however often it is sent.
    """

    conversation_id: uuid.UUID
    context: OrgContext
    source: AgentSource
    text: str
    delivery_key: str
    sender: InputSender
    details: Mapping[str, str] = field(default_factory=dict)
    separate_turn: bool = False


type InboxPost = UserMessage | UserSteer | StartedInput | AgentInput


@dataclass(frozen=True, slots=True)
class RoomAssignmentInput:
    """Deliver the message already admitted to this specific assignment."""

    context: RoomExecutionContext
    delivery_id: uuid.UUID


def _sender_binding(sender: InputSender | None) -> dict[str, JsonValue] | None:
    if sender is None:
        return None
    return {key: str(value) if value is not None else None for key, value in asdict(sender).items()}


def inbox_gate_value(post: InboxPost) -> tuple[GateScope, dict[str, JsonValue]]:
    """Bind every writable field and the destination; keep ORM state out of the proof."""
    if isinstance(post.context, RoomExecutionContext):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if isinstance(post, UserMessage):
        source, target = "chat", post.conversation_id
        body: dict[str, JsonValue] = {
            "client_request_id": post.client_request_id,
            "input_payload": post.input_payload,
            "attachment_ids": [str(item) for item in post.attachment_ids],
            "checkpoint_id": post.checkpoint_id,
            "priority": post.priority,
            "input_id": str(post.input_id) if post.input_id is not None else None,
        }
        if post.position is not None:
            body["position"] = post.position
    elif isinstance(post, StartedInput):
        source, target = post.source, post.run.conversation_id
        body = {
            "client_request_id": post.client_request_id,
            "input_payload": post.input_payload,
            "attachment_ids": [str(item) for item in post.attachment_ids],
            "run_id": str(post.run.id),
            "checkpoint_id": post.checkpoint_id,
            "sender": _sender_binding(post.sender),
        }
    elif isinstance(post, UserSteer):
        source, target = USER_STEER, post.conversation_id
        body = {
            "client_request_id": str(post.client_request_id),
            "run_id": str(post.run_id),
            "text": post.text,
            "queue_if_completed": post.queue_if_completed,
            "check_current_policy": post.check_current_policy,
            "attachment_ids": [str(item) for item in post.attachment_ids],
            "resources": post.resources.model_dump(mode="json") if post.resources else None,
            "queued_extras": asdict(post.queued_extras) if post.queued_extras else None,
        }
    else:
        source, target = post.source, post.conversation_id
        body = {
            "text": post.text,
            "delivery_key": post.delivery_key,
            "sender": _sender_binding(post.sender),
            "details": dict(post.details),
        }
    path = post.gate_path if isinstance(post, UserMessage) else "unintegrated"
    if isinstance(post, AgentInput) and post.separate_turn:
        if post.source != SUBAGENT_RESULT:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        path = "web_ingress"
        body["separate_turn"] = True
    if isinstance(post, UserSteer) and post.change_binding is not None:
        path = "web_ingress"
        body["change_binding"] = post.change_binding
    agent_sent = isinstance(post, AgentInput) or (
        isinstance(post, StartedInput)
        and (post.sender is not None or post.source == "team_message")
    )
    scope = GateScope.from_context(
        post.context, target, "inbox", source, path=path, sender="agent" if agent_sent else "user"
    )
    return scope, body


@dataclass(frozen=True, slots=True)
class InboxReceipt:
    placement: Placement
    created: bool
    input: ConversationRunInput | None = None
    steer: ConversationRunSteer | None = None

    @property
    def queued(self) -> ConversationRunInput:
        """The next-run input this post became."""
        if self.input is None:
            raise RuntimeError("the post was given to a run, not queued")
        return self.input

    @property
    def given(self) -> ConversationRunSteer:
        """The instruction the conversation's run was given."""
        if self.steer is None:
            raise RuntimeError("the post was queued, not given to a run")
        return self.steer


def delivery_id(source: str, delivery_key: str) -> uuid.UUID:
    """The request id an agent's delivery takes in either table."""
    return uuid.uuid5(_DELIVERY, f"{source}:{delivery_key}")


async def admit_inbox_post(db: AsyncSession, post: InboxPost) -> InboxReceipt:
    scope, body = inbox_gate_value(post)
    policy = await current_web_ingress_policy(db, scope.tenant_id)
    if isinstance(post, AgentInput) and post.separate_turn:
        from app.conversation_gate.ingress import admit_result_notice

        proof = await admit_result_notice(policy, scope, body)
    else:
        checked, proof = await admit_input(policy, scope, body)
        if isinstance(post, AgentInput):
            post = replace(post, text=checked["text"], details=checked["details"])
        elif isinstance(post, UserSteer):
            post = replace(
                post,
                text=checked["text"],
                resources=ChatResourceContextRequest.model_validate(checked["resources"])
                if post.resources
                else None,
                queued_extras=replace(post.queued_extras, **checked["queued_extras"])
                if post.queued_extras
                else None,
            )
        else:
            post = replace(post, input_payload=checked["input_payload"])
    return await post_to_inbox(db, post, admitted=proof, policy_version=proof.policy_version)


async def post_to_inbox(
    db: AsyncSession,
    post: InboxPost | RoomAssignmentInput | RoomResumeInput,
    *,
    admitted: Admitted | None = None,
    policy_version: str | None = None,
    checked_change: CheckedChange | None = None,
) -> InboxReceipt:
    """Record ``post`` for its conversation. The caller commits, then dispatches.

    After the commit a ``next_run`` receipt needs ``dispatch_next_for_conversation`` (the
    queue recovery also finds it); the other placements need nothing.
    """
    if isinstance(post, RoomAssignmentInput):
        from app.conversation_gate.room_delivery import record_room_input

        if admitted is not None or policy_version is not None:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        stored = await record_room_input(db, post.context, post.delivery_id)
        return InboxReceipt("next_run", stored.created, input=stored.input)
    if isinstance(post.context, RoomExecutionContext):
        from app.services.room_work_resume import RoomResumeInput, record_room_resume_input

        if (
            not isinstance(post, RoomResumeInput)
            or admitted is not None
            or policy_version is not None
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        return InboxReceipt("started", True, input=await record_room_resume_input(db, post))
    if not isinstance(post, (UserMessage, UserSteer, StartedInput, AgentInput)):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if isinstance(post, AgentInput):
        post = replace(post, details=dict(post.details))
    elif isinstance(post, StartedInput):
        post = replace(
            post,
            input_payload=deepcopy(post.input_payload),
            attachment_ids=list(post.attachment_ids),
        )
    else:
        post = deepcopy(post)
    scope, body = inbox_gate_value(post)
    verified = require_admitted(admitted, scope, body, policy_version=policy_version)
    if checked_change and (post != checked_change.steer or verified != checked_change.proof):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    receipt = await _record_post(db, post, verified, checked_change)
    if receipt.created and receipt.input is not None:
        if _run_is_held_to_the_input_policy(post, scope):
            pin_admission_guardrails(receipt.input, verified)
        else:
            mark_unpinned_input(receipt.input, scope.tenant_id)
    if receipt.created and isinstance(post, AgentInput):
        from app.conversation_gate.observations import record_input

        await record_input(db, verified)
    return receipt


def _run_is_held_to_the_input_policy(post: InboxPost, scope: GateScope) -> bool:
    if isinstance(post, StartedInput):
        return ADMISSION_METADATA_KEY in (post.run.metadata_json or {})
    return isinstance(post, AgentInput) or scope.path == "web_ingress"


async def _record_post(
    db: AsyncSession, post: InboxPost, admitted: Admitted, checked_change: CheckedChange | None
) -> InboxReceipt:
    if isinstance(post, UserMessage):
        stored = await enqueue_input_with_result(
            db,
            conversation_id=post.conversation_id,
            context=post.context,
            client_request_id=post.client_request_id,
            source="chat",
            input_payload=post.input_payload,
            attachment_ids=post.attachment_ids,
            checkpoint_id=post.checkpoint_id,
            priority=post.priority,
            position=post.position,
            input_id=post.input_id,
            web_admission=admitted,
        )
        return InboxReceipt("next_run", stored.created, input=stored.input)
    if isinstance(post, StartedInput):
        if post.source == "team_message" or "team_question_start" in (post.run.metadata_json or {}):
            from app.team.activation import posting

            if post.source != "team_message" or posting.get() != post.run.id:
                raise GateRejected(GateReason.INVALID_ADMISSION)
        bound = await persist_direct_input(
            db,
            run=post.run,
            context=post.context,
            client_request_id=post.client_request_id,
            input_payload=post.input_payload,
            attachment_ids=post.attachment_ids,
            source=post.source,
            checkpoint_id=post.checkpoint_id,
        )
        if post.sender is not None:
            bound.sender_conversation_id = post.sender.conversation_id
            bound.sender_run_id = post.sender.run_id
            bound.sender_task_id = post.sender.task_id
            await db.flush()
        return InboxReceipt("started", True, input=bound)
    if isinstance(post, UserSteer):
        from app.services.conversation_run_steers import admit_steer

        row = await admit_steer(
            db,
            conversation_id=post.conversation_id,
            run_id=post.run_id,
            context=post.context,
            client_request_id=post.client_request_id,
            text=post.text,
            queue_if_completed=post.queue_if_completed,
            check_current_policy=post.check_current_policy,
            attachment_ids=post.attachment_ids,
            resources=post.resources,
            queued_extras=post.queued_extras,
            checked_change=checked_change,
        )
        return InboxReceipt(_steer_placement(row), True, steer=row)
    return await _post_agent_input(db, post, admitted)


def _steer_placement(row: ConversationRunSteer) -> Placement:
    if row.status == "held":
        return "held"
    return "next_run" if row.status == "queued" else "running"


async def _require_sender(db: AsyncSession, post: AgentInput, target: Conversation) -> None:
    """The sender is what its source says it is, and belongs to the same owner.

    A parent's follow-up goes only to the hidden conversation of a job that parent
    started. A result goes to its parent or its proven active main successor.
    Nothing else enters a job's conversation. Conversations share one owner.
    """
    sender = post.sender
    if target.source == ROOM_SOURCE:
        raise _not_found()
    origin = (
        select(Conversation.id)
        .join(ConversationRun, ConversationRun.conversation_id == Conversation.id)
        .where(
            Conversation.id == sender.conversation_id,
            ConversationRun.id == sender.run_id,
            Conversation.source != ROOM_SOURCE,
            private_scope_predicate(Conversation, post.context),
            private_scope_predicate(ConversationRun, post.context),
        )
    )
    if post.source in (PARENT_INSTRUCTION, SUBAGENT_RESULT):
        parent, child = (
            (sender.conversation_id, target.id)
            if post.source == PARENT_INSTRUCTION
            else (target.id, sender.conversation_id)
        )
        job = await db.scalar(
            select(IndependentChatJob.id).where(
                IndependentChatJob.id == sender.task_id,
                IndependentChatJob.parent_conversation_id == parent,
                IndependentChatJob.child_conversation_id == child,
                private_scope_predicate(IndependentChatJob, post.context),
                origin.exists(),
            )
        )
        if job is None and post.source == SUBAGENT_RESULT and post.separate_turn:
            from app.conversation_gate.ingress import RESULT_NOTICE
            from app.services.independent_job_runs import current_job_run
            from app.services.moldy_results import eligible

            original = await db.scalar(
                select(IndependentChatJob).where(
                    private_scope_predicate(IndependentChatJob, post.context),
                    IndependentChatJob.id == sender.task_id,
                    IndependentChatJob.child_conversation_id == child,
                    IndependentChatJob.parent_agent_id == target.agent_id,
                    IndependentChatJob.origin == "user",
                    origin.exists(),
                )
            )
            if (
                original
                and original.result_owed
                and sender.run_id
                and post.text == RESULT_NOTICE
                and post.details
                == {
                    "task-id": str(original.id),
                    "agent-name": "subagent",
                    "status": "success",
                }
                and (latest := await current_job_run(db, original, post.context))
                and latest.id == sender.run_id
                and latest.status == "completed"
                and post.delivery_key == f"{original.id}:{sender.run_id}:success"
                and await eligible(db, post.context, original, destination=target.id)
            ):
                return
        if job is None:
            raise _not_found()
        return
    if target.source == INDEPENDENT_JOB_SOURCE or sender.conversation_id in (None, target.id):
        raise _not_found()
    if await db.scalar(origin) is None:
        raise _not_found()


async def _delivered(db: AsyncSession, post: AgentInput) -> InboxReceipt | None:
    steer = await db.scalar(
        select(ConversationRunSteer).where(
            ConversationRunSteer.conversation_id == post.conversation_id,
            ConversationRunSteer.source == post.source,
            ConversationRunSteer.delivery_key == post.delivery_key,
            private_scope_predicate(ConversationRunSteer, post.context),
        )
    )
    if steer is not None:
        return InboxReceipt(_steer_placement(steer), False, steer=steer)
    queued = await db.scalar(
        select(ConversationRunInput).where(
            ConversationRunInput.conversation_id == post.conversation_id,
            ConversationRunInput.source == post.source,
            ConversationRunInput.delivery_key == post.delivery_key,
            owned_input_predicate(post.context),
        )
    )
    return InboxReceipt("next_run", False, input=queued) if queued is not None else None


async def _post_agent_input(db: AsyncSession, post: AgentInput, admitted: Admitted) -> InboxReceipt:
    from app.services.conversation_run_steers import admit_agent_steer, lock_steer_conversation

    if not settings.inbox_agent_sources_enabled:
        raise InboxClosed()
    if post.source not in AGENT_SOURCES or not 1 <= len(post.delivery_key) <= 200:
        raise ValueError("unknown inbox source or delivery key")
    if not post.text.strip() or "\x00" in post.text:
        raise ValueError("inbox text is empty or not text")
    text = render(post.source, post.text, post.details)
    job_child = post.source == PARENT_INSTRUCTION
    await lock_steer_conversation(db, post.conversation_id, post.context, job_child=job_child)
    target = await lock_owned_conversation(
        db, conversation_id=post.conversation_id, context=post.context
    )
    await _require_sender(db, post, target)
    from app.conversation_gate.admission_versions import (
        locked_web_publication,
        recheck_web_versions,
    )

    published, version = locked_web_publication(db, post.context.tenant_id)
    await recheck_web_versions(db, admitted, tenant_version=version, published=published)
    delivered = await _delivered(db, post)
    if delivered is not None:
        return delivered
    target.memory_external_content_at = target.memory_external_content_at or datetime.now(UTC)
    separate = post.source == SUBAGENT_RESULT and post.separate_turn
    steer = (
        None
        if separate
        else await admit_agent_steer(
            db,
            conversation=target,
            context=post.context,
            admitted=admitted,
            source=post.source,
            text=text,
            client_request_id=delivery_id(post.source, post.delivery_key),
            delivery_key=post.delivery_key,
            sender=post.sender,
        )
    )
    if steer is not None:
        return InboxReceipt(_steer_placement(steer), True, steer=steer)
    input_id = new_inbox_id(steer=False)
    stored = await enqueue_input_with_result(
        db,
        conversation_id=post.conversation_id,
        context=post.context,
        client_request_id=f"inbox:{delivery_id(post.source, post.delivery_key)}",
        source=post.source,
        input_payload={"messages": [{"role": "user", "content": text, "id": str(input_id)}]},
        attachment_ids=[],
        checkpoint_id=None,
        priority=-1 if separate else 0,
        input_id=input_id,
        sender=post.sender,
        delivery_key=post.delivery_key,
        job_child=job_child,
    )
    return InboxReceipt("next_run", stored.created, input=stored.input)


@dataclass(frozen=True, slots=True)
class InboxItem:
    """One input that has not finished reaching the conversation."""

    id: uuid.UUID
    kind: Literal["input", "steer"]
    source: str
    status: str
    placement: Placement
    text: str | None
    run_id: uuid.UUID | None
    sender_conversation_id: uuid.UUID | None
    sender_run_id: uuid.UUID | None
    sender_task_id: uuid.UUID | None
    created_at: datetime


async def list_inbox(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    context: OrgContext,
    *,
    input_text: Callable[[ConversationRunInput], str | None] | None = None,
) -> list[InboxItem]:
    """What waits in the conversation, in the order it will be taken.

    What the working run is given comes first (by its sequence), then the inputs for later
    runs (by the queue's order). An instruction that became a next-run input is listed
    once, as that input, with the source it was sent as.
    """
    conversation = await load_private_conversation(db, conversation_id, context)
    if conversation is None:
        raise _not_found()
    steer_query = select(ConversationRunSteer).where(
        ConversationRunSteer.conversation_id == conversation_id,
        private_scope_predicate(ConversationRunSteer, context),
        ConversationRunSteer.status.in_(("pending", "held", "queued", "needs_review")),
    )
    if conversation.source == INDEPENDENT_JOB_SOURCE:
        stopped = select(IndependentChatJob.id).where(
            IndependentChatJob.id == ConversationRunSteer.sender_task_id,
            IndependentChatJob.child_conversation_id == conversation.id,
            IndependentChatJob.cancel_requested_at.is_not(None)
            | IndependentChatJob.timed_out_at.is_not(None),
        )
        steer_query = steer_query.where(
            ~(
                (ConversationRunSteer.source == PARENT_INSTRUCTION)
                & (ConversationRunSteer.status == "needs_review")
                & ConversationRunSteer.delivery_started_at.is_(None)
                & stopped.exists()
            )
        )
    steers = list(await db.scalars(steer_query.order_by(ConversationRunSteer.sequence)))
    inputs = list(
        await db.scalars(
            select(ConversationRunInput)
            .where(
                ConversationRunInput.conversation_id == conversation_id,
                owned_input_predicate(context),
                ConversationRunInput.status == "pending",
                ConversationRunInput.source.notin_(COMMAND_SOURCES),
            )
            .order_by(
                (ConversationRunInput.source == "goal_followup").asc(),
                ConversationRunInput.priority.desc(),
                ConversationRunInput.position,
                ConversationRunInput.created_at,
            )
        )
    )
    rolled = {row.queued_input_id: row for row in steers if row.queued_input_id is not None}
    items = [
        InboxItem(
            id=row.id,
            kind="steer",
            source=row.source,
            status=row.status,
            placement="held" if row.status == "held" else "running",
            text=row.text,
            run_id=row.run_id,
            sender_conversation_id=row.sender_conversation_id,
            sender_run_id=row.sender_run_id,
            sender_task_id=row.sender_task_id,
            created_at=row.created_at,
        )
        for row in steers
        if row.status != "queued"
    ]
    for queued in inputs:
        origin = rolled.get(queued.id)
        items.append(
            InboxItem(
                id=queued.id,
                kind="input",
                source=(
                    origin.source
                    if origin is not None
                    else "user_message"
                    if queued.source == "chat"
                    else USER_STEER
                    if queued.source == "steer"
                    else queued.source
                ),
                status=queued.status,
                placement="next_run",
                text=input_text(queued) if input_text else input_preview(queued.input_payload),
                run_id=None,
                sender_conversation_id=queued.sender_conversation_id,
                sender_run_id=queued.sender_run_id,
                sender_task_id=queued.sender_task_id,
                created_at=queued.created_at,
            )
        )
    return items
