"""A parked task has a committed root interrupt and no active worker slot."""

from contextvars import ContextVar
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.checkpoint_messages import run_checkpoint
from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
from app.authz.execution_access import utc
from app.authz.org_context import OrgContext
from app.config import settings
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import ExecutionRequest, Participant
from app.models.model import Model
from app.models.team import Message, Task, Team
from app.services.execution_contract.budget import Quote, money
from app.services.execution_contract.identity import ContractError, digest
from app.team.access import clock, deny
from app.team.continuation import only_interrupt

WAIT = "team_reply_wait"
RESUME = "team_reply_resume"
permitted_parent: ContextVar[UUID | None] = ContextVar("team_reply_parent", default=None)


async def price(
    db: AsyncSession, team: Team, run: ConversationRun, *, delegated_agent: UUID | None = None
) -> Quote:
    cap = settings.team_messaging_budget
    if not cap or not team.budget or team.budget > cap or not settings.team_messaging_enabled:
        raise ContractError("budget_required")
    row = (
        await db.execute(
            select(Agent, Model)
            .join(Model, Agent.model_id == Model.id)
            .where(
                Agent.id == (delegated_agent or run.agent_id),
                Agent.tenant_id == team.tenant_id,
                Agent.org_id == team.org_id,
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if not row:
        raise deny()
    agent, model = row
    if (
        model.tenant_id not in (None, team.tenant_id)
        or model.kind != "chat"
        or agent.model_fallback_list
        or not model.context_window
        or model.context_window < 1
        or not model.max_output_tokens
        or model.max_output_tokens < 1
        or model.cost_per_input_token is None
        or model.cost_per_output_token is None
        or model.cost_per_input_token < 0
        or model.cost_per_output_token < 0
    ):
        raise ContractError("unpriced")
    maximum = money(
        model.cost_per_input_token * model.context_window
        + model.cost_per_output_token * model.max_output_tokens
    )
    if maximum <= 0 or maximum > min(cap, team.budget):
        raise ContractError("budget_exceeded")
    return Quote(maximum, rate_version(model), model.provider)


def rate_version(model: Model) -> str:
    return digest(
        [
            str(model.id),
            model.provider,
            model.model_name,
            model.context_window,
            model.max_output_tokens,
            str(model.cost_per_input_token),
            str(model.cost_per_output_token),
        ]
    )


async def checkpoint(
    db: AsyncSession, ctx: OrgContext, run: ConversationRun, qid: UUID
) -> tuple[str, str]:
    saver = await conversation_checkpointer(str(run.conversation_id), ctx, db=db)
    saved = await run_checkpoint(run.conversation_id, run.id, saver=saver, tenant_id=ctx.tenant_id)
    head = await saver.aget_tuple(
        {"configurable": {"thread_id": str(run.conversation_id), "checkpoint_ns": ""}}
    )
    if not saved or not head or head.checkpoint["id"] != saved.checkpoint["id"]:
        raise deny()
    _, item = only_interrupt(saved, qid)
    return saved.checkpoint["id"], item.id


async def inspect_wait(
    db: AsyncSession, run: ConversationRun, request: ExecutionRequest
) -> tuple[Task, Message, str, str] | None:
    if request.source_kind != "start" or not request.origin_request_id:
        return None
    row = (
        await db.execute(
            select(Team, Task)
            .join(Task, Task.team_id == Team.id)
            .join(Participant, Participant.participant_id == Task.participant_id)
            .where(
                Team.request_id == request.origin_request_id,
                Participant.run_id == run.id,
                Participant.request_id == request.request_id,
                Task.mode == "independent",
                Task.waiting_for.is_not(None),
                Task.interrupt.is_(None),
            )
            .with_for_update(of=Team)
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if not row:
        return None
    team, task = row
    q = await db.get_one(Message, task.waiting_for, with_for_update=True, populate_existing=True)
    ctx = OrgContext(team.org_id, team.tenant_id, team.user_id)
    cp, iid = await checkpoint(db, ctx, run, q.id)
    if (
        team.closed
        or task.state != "waiting"
        or q.team_id != team.id
        or not q.required
        or q.sender_id != task.id
        or q.source_run_id != run.id
        or run.cancel_requested_at
        or q.source_generation != run.owner_generation
        or utc(q.consume_before or q.expires_at) <= await clock(db)
    ):
        raise deny()
    return task, q, cp, iid


async def bind_interrupt(db: AsyncSession, run: ConversationRun, request: ExecutionRequest) -> bool:
    proof = await inspect_wait(db, run, request)
    if not proof:
        return False
    task, q, cp, iid = proof
    if run.interrupt_id and run.interrupt_id != iid:
        raise deny()
    task.checkpoint = cp
    task.interrupt = run.interrupt_id = iid
    run.metadata_json = {
        **(run.metadata_json or {}),
        "team_user_decision": q.decision == "user",
        WAIT: {"question": str(q.id), "task": str(task.id), "checkpoint": cp, "version": q.version},
    }
    return True


async def retire_wait(db: AsyncSession, task: Task) -> None:
    """A retired question keeps its original checkpoint, but has no remaining resume right."""
    from app.models.execution_contract import Continuation
    from app.services.execution_contract.operations import cancel_plans

    record = (
        await db.execute(
            select(ConversationRun, ExecutionRequest, Continuation)
            .join(Participant, Participant.run_id == ConversationRun.id)
            .join(ExecutionRequest, ExecutionRequest.request_id == Participant.request_id)
            .join(Continuation, Continuation.request_id == ExecutionRequest.request_id)
            .where(
                Participant.participant_id == task.participant_id,
                ExecutionRequest.source_kind == "start",
                ExecutionRequest.source_id == str(task.delegation_id),
                ExecutionRequest.state == "waiting",
                ConversationRun.status == "interrupted",
                ConversationRun.conversation_id == task.conversation_id,
                Continuation.target_run_id == ConversationRun.id,
                Continuation.wait_kind == "team_reply",
                Continuation.consumed_at.is_(None),
                Continuation.resumed_run_id.is_(None),
            )
            .with_for_update(of=(ExecutionRequest, Continuation))
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if not record:
        return
    run, request, continuation = record
    if continuation.decision_ref != run.interrupt_id or WAIT not in (run.metadata_json or {}):
        raise deny()
    continuation.consumed_at = await clock(db)
    request.state = "canceled" if task.state == "canceled" else "expired"
    run.error_code = "team_reply_closed"
    await cancel_plans(db, request.request_id)


async def unfinished(db: AsyncSession, run: ConversationRun) -> bool:
    if run.execution_contract_version != 1 or run.source not in ("start", "resume"):
        return False
    task = await db.scalar(
        select(Task)
        .join(Participant, Participant.participant_id == Task.participant_id)
        .where(
            Task.mode == "independent",
            Participant.run_id == run.id,
            Task.conversation_id == run.conversation_id,
        )
    )
    if not task:
        return False
    if task.state in ("expired", "canceled", "waiting"):
        return True
    from sqlalchemy.orm import aliased

    answered = aliased(Message)
    return bool(
        await db.scalar(
            select(Message.id)
            .filter_by(team_id=task.team_id, sender_id=task.id, kind="question", required=True)
            .where(
                Message.decision != "cycle",
                ~select(answered.id)
                .where(
                    answered.team_id == task.team_id,
                    answered.question_id == Message.id,
                    answered.recipient_id == task.id,
                    answered.state == "consumed",
                    answered.read_at.is_not(None),
                    answered.consuming_checkpoint.is_not(None),
                )
                .exists(),
            )
            .limit(1)
        )
    )


async def hidden_interrupt(db: AsyncSession, run: ConversationRun) -> str | None:
    """The public stream reports only user-facing interrupts. Prove private waits in storage."""
    from app.services.execution_contract.admission import request_for_run

    if run.execution_contract_version != 1:
        return None
    request = await request_for_run(db, run.id)
    if not request:
        return None
    try:
        proof = await inspect_wait(db, run, request)
    except ContractError:
        return None
    return proof[3] if proof else None
