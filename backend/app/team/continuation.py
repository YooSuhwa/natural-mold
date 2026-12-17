"""Park a delegated node on native checkpoint evidence and resume only that interrupt."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple
from langgraph.checkpoint.serde.types import INTERRUPT, RESUME
from langgraph.types import Command, Interrupt, interrupt
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.checkpoint_messages import run_checkpoint
from app.agent_runtime.delegated_child_checkpoint import checked_child_id
from app.agent_runtime.delegated_child_control import current_delegation_id
from app.chat_recovery.fence import current_run_fence, open_run_session
from app.security.ag_ui_delivery_envelope import (
    DeliveryIdentity,
    InvalidDelivery,
    admit_private_delivery,
    open_delivery,
)
from app.services.execution_contract.budget import Quote
from app.services.execution_contract.identity import digest
from app.team.access import _child, deny
from app.team.delivery import Input, _dispatch, pending, prepare
from app.team.messages import TeamSession, question, wait_for_reply
from app.tenancy.checkpoint_audit import run_configurable


@dataclass(frozen=True)
class Proof:
    root: str
    child: str
    interrupt_id: str


def waiting(qid: UUID) -> dict[str, str]:
    return {"type": "team_reply_wait", "question_id": str(qid)}


def only_interrupt(saved: CheckpointTuple, qid: UUID) -> tuple[str, Interrupt]:
    writes = [
        (key, channel, values)
        for key, channel, values in saved.pending_writes or ()
        if channel in (INTERRUPT, RESUME)
    ]
    if len(writes) != 1:
        raise deny()
    key, channel, items = writes[0]
    if channel != INTERRUPT:
        raise deny()
    if not isinstance(items, (list, tuple)) or len(items) != 1:
        raise deny()
    item = items[0]
    if (
        type(item) is not Interrupt
        or item.value != waiting(qid)
        or not item.id
        or item.response_schema is not None
    ):
        raise deny()
    return key, item


async def evidence(
    db: AsyncSession, s: TeamSession, saver: BaseCheckpointSaver[Any], qid: UUID
) -> Proof:
    team, source = await s.begin(db)
    fence = s.fence
    task = source.task
    if task.mode != "delegated":
        raise deny()
    q = await question(db, team, qid)
    if (
        not q.required
        or q.sender_id != task.id
        or q.source_run_id != fence.run_id
        or q.source_generation != fence.generation
    ):
        raise deny()
    child = await _child(db, source.participant, task.delegation_id)
    root = await run_checkpoint(
        fence.conversation_id, fence.run_id, saver=saver, tenant_id=fence.tenant.tenant_id
    )
    config = run_configurable(str(fence.conversation_id), fence.run_id, fence.tenant.tenant_id)
    head = await saver.aget_tuple({"configurable": {**config, "checkpoint_ns": ""}})
    if not root or not head or head.checkpoint["id"] != root.checkpoint["id"]:
        raise deny()
    root_task, outer = only_interrupt(root, qid)
    if child.checkpoint_ns != f"tools:{root_task}":
        raise deny()
    saved = await saver.aget_tuple(
        {"configurable": {**config, "checkpoint_ns": child.checkpoint_ns}}
    )
    if not saved:
        raise deny()
    cp = checked_child_id(
        saved,
        fence.conversation_id,
        fence.run_id,
        fence.tenant.tenant_id,
        child.checkpoint_ns,
        child.tool_call_id,
    )
    local, inner = only_interrupt(saved, qid)
    if (
        not cp
        or inner.id != outer.id
        or inner.id != Interrupt.from_ns(None, f"{child.checkpoint_ns}|team_wait:{local}").id
    ):
        raise deny()
    return Proof(root.checkpoint["id"], cp, inner.id)


async def park(db: AsyncSession, s: TeamSession, saver: BaseCheckpointSaver[Any], qid: UUID) -> str:
    proof = await evidence(db, s, saver, qid)
    return await wait_for_reply(db, s, qid, checkpoint=proof.child, interrupt=proof.interrupt_id)


async def binding(
    db: AsyncSession, s: TeamSession, saver: BaseCheckpointSaver[Any], mid: UUID
) -> tuple[DeliveryIdentity, dict[str, Any]]:
    team, receiver, m, plan, _ = await pending(db, s, mid)
    if not m.question_id or m.kind not in ("decision", "reply"):
        raise deny()
    q = await question(db, team, m.question_id)
    proof = await evidence(db, s, saver, q.id)
    task = receiver.task
    if (
        task.state != "waiting"
        or task.waiting_for != q.id
        or task.interrupt != proof.interrupt_id
        or task.checkpoint != proof.child
    ):
        raise deny()
    f = s.fence
    ctx = f.tenant
    identity = DeliveryIdentity(
        ctx.tenant_id,
        ctx.org_id,
        ctx.user_id,
        f.conversation_id,
        str(task.id),
        f.run_id,
        "resume",
        None,
        proof.root,
        purpose="moldy.team-reply.v1",
    )
    return identity, {
        "team": str(team.id),
        "task": str(task.id),
        "question": str(q.id),
        "revision": q.version,
        "answer": str(m.id),
        "generation": f.generation,
        "checkpoint": proof.child,
        "interrupt": proof.interrupt_id,
        "plan": plan,
    }


async def reserve_reply(
    db: AsyncSession, s: TeamSession, saver: BaseCheckpointSaver[Any], mid: UUID, quote: Quote
) -> str:
    identity, payload = await binding(db, s, saver, mid)
    delivery = await prepare(db, s, mid, quote)
    return await admit_private_delivery(db, identity, {**payload, "delivery": str(delivery.id)})


@dataclass
class Reply:
    item: Input
    question_id: UUID
    interrupt_id: str
    delegation_id: UUID
    taken: bool = False

    def pointer(self) -> dict[str, str]:
        return {
            "team_reply": digest(
                [str(self.item.attempt_id), str(self.item.message_id), self.interrupt_id]
            )
        }


async def _claim_reply(
    db: AsyncSession, s: TeamSession, saver: BaseCheckpointSaver[Any], mid: UUID, blob: str
) -> Reply:
    from sqlalchemy import select

    from app.models.team import Delivery, Task

    identity, payload = await binding(db, s, saver, mid)
    delivery = await db.scalar(
        select(Delivery).filter_by(
            team_id=s.team_id, task_id=s.task_id, message_id=mid, active=True, state="reserved"
        )
    )
    if not delivery:
        raise deny()
    try:
        verified = await open_delivery(db, identity, blob)
    except InvalidDelivery as exc:
        raise deny() from exc
    if verified != {**payload, "delivery": str(delivery.id)}:
        raise deny()
    item = await _dispatch(db, s, mid, sealed=True)
    actor = await db.get_one(Task, s.task_id)
    return Reply(item, UUID(payload["question"]), payload["interrupt"], actor.delegation_id)


_active: ContextVar[Reply | None] = ContextVar("team_reply", default=None)


@asynccontextmanager
async def resume_scope(
    s: TeamSession, saver: BaseCheckpointSaver[Any], mid: UUID, blob: str
) -> AsyncIterator[Command]:
    if _active.get() or current_run_fence() != s.fence:
        raise deny()
    async with open_run_session(s.fence) as db:
        reply = await _claim_reply(db, s, saver, mid, blob)
        if current_delegation_id() != reply.delegation_id:
            raise deny()
        await db.commit()
    token = _active.set(reply)
    try:
        yield Command(resume={reply.interrupt_id: reply.pointer()})
    finally:
        reply.taken = True
        _active.reset(token)


def receive(qid: UUID) -> Input:
    value = interrupt(waiting(qid))
    active = _active.get()
    if (
        not active
        or active.taken
        or active.question_id != qid
        or active.delegation_id != current_delegation_id()
        or value != active.pointer()
    ):
        raise deny()
    active.taken = True
    return active.item
