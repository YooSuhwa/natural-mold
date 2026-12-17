"""Return proved local writes without invoking a tool or trusting its public name."""

import hmac
import json
from uuid import UUID

from langchain_core.messages import ToolMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat_recovery.fence import RunFence, open_run_session
from app.chat_recovery.identity import recovery_digest
from app.chat_recovery.receipts import ToolDispatch, ToolRecoveryBlocked
from app.conversation_gate.decisions import GateRejected
from app.models.conversation_run import ConversationRunToolReceipt
from app.models.execution_contract import Attempt, Effect
from app.models.team import Message
from app.services.execution_contract.identity import ContractError, digest
from app.team.delivery import checked_body
from app.team.messages import TeamSession, teammates
from app.team.runtime import runtime_session


def signature(
    fence: RunFence, call: ToolDispatch, task: UUID, content: str, generation: int
) -> str:
    return recovery_digest(
        fence.tenant.tenant_id,
        "team-tool-result",
        [
            str(fence.tenant.org_id),
            str(fence.tenant.user_id),
            str(fence.conversation_id),
            str(fence.run_id),
            generation,
            call.storage_id,
            call.arguments_sha256,
            call.logical_digest,
            call.slot,
            call.tool_name,
            str(task),
            content,
        ],
    )


def blocked() -> ToolRecoveryBlocked:
    return ToolRecoveryBlocked("recovery_effect_unconfirmed")


async def verified(
    db: AsyncSession,
    s: TeamSession,
    call: ToolDispatch,
    receipt: ConversationRunToolReceipt,
    *,
    takeover: bool = False,
) -> ToolMessage:
    fence = s.fence
    data = receipt.result_json
    if (
        receipt.status != "completed"
        or receipt.effect_kind != "external_write"
        or receipt.tenant_id != fence.tenant.tenant_id
        or receipt.org_id != fence.tenant.org_id
        or receipt.owner_generation > fence.generation
        or receipt.arguments_sha256 != call.arguments_sha256
        or receipt.tool_name != call.tool_name
        or not data
        or data.get("name") != call.tool_name
        or data.get("tool_call_id") != call.call_id
        or not isinstance(data.get("content"), str)
        or not isinstance(data.get("team_proof"), str)
    ):
        raise blocked()
    content = data["content"]
    if not hmac.compare_digest(
        data["team_proof"], signature(fence, call, s.task_id, content, receipt.owner_generation)
    ):
        raise blocked()
    team, source = await s.begin(db)
    actor = source.participant
    recorded = (
        await db.execute(
            select(Attempt, Effect)
            .join(Effect, Effect.effect_id == Attempt.effect_id)
            .where(
                Attempt.run_id == fence.run_id,
                Attempt.participant_id == actor.participant_id,
                Attempt.storage_id == call.storage_id,
                Attempt.owner_generation == receipt.owner_generation,
                Attempt.outcome == "completed",
                Attempt.ended_at.is_not(None),
                Effect.request_id == actor.request_id,
                Effect.path_id == actor.path_id,
                Effect.effect_kind == "tool",
                Effect.item_key == str(call.invocation_id or "single"),
                Effect.slot_key == (call.slot or call.storage_id),
                Effect.call_id == call.call_id,
                Effect.args_digest == (call.logical_digest or call.arguments_sha256),
                Effect.state == "completed",
            )
        )
    ).one_or_none()
    if not recorded or recorded[1].result_ref != str(recorded[0].attempt_id):
        raise blocked()
    result = json.loads(content)
    if call.tool_name in ("start_team_task", "wait_team_task"):
        from app.team.split_proof import verify_tool

        await verify_tool(db, team, source, fence, call.tool_name, call.call_id, result)
    elif call.tool_name == "list_teammates":
        if result != await teammates(db, s):
            raise blocked()
    elif call.tool_name == "request_user_decision":
        from app.authz.execution_access import utc
        from app.team.access import clock, screen
        from app.team.messages import question

        if not isinstance(result, dict) or result.get("status") != "user_decision":
            raise blocked()
        q = await question(db, team, UUID(str(result.get("question_id"))))
        if (
            q.recipient_id != source.task.id
            or not q.reason
            or utc(q.consume_before or q.expires_at) <= await clock(db)
            or (s.activation and (q.id != s.activation or q.consuming_run_id != fence.run_id))
        ):
            raise blocked()
        author = await s.bind(db, team, q.sender_id, "read")
        await checked_body(db, q, author, source)
        if takeover and q.decision == "decision" and q.accepted_at:
            answer = await db.scalar(
                select(Message).filter_by(
                    team_id=team.id,
                    question_id=q.id,
                    kind="decision",
                    sender_id=source.task.id,
                    recipient_id=author.task.id,
                    source_run_id=fence.run_id,
                    source_generation=receipt.owner_generation,
                    delivery_key=digest([str(fence.tenant.user_id), str(q.id), q.version - 1]),
                )
            )
            if (
                not answer
                or answer.state not in ("next", "hold")
                or answer.read_at
                or not q.required
                or author.task.waiting_for != q.id
                or not source.run.runtime_materialization_sha256
            ):
                raise blocked()
            await checked_body(db, answer, source, author)
        elif q.decision != "user" or q.accepted_at:
            raise blocked()
        if (await screen(db, source, author, q.reason))[0] != q.reason:
            raise blocked()
    elif call.tool_name in ("send_team_message", "reply_team_message"):
        row = await db.scalar(
            select(Message).filter_by(
                team_id=team.id,
                sender_id=s.task_id,
                source_run_id=fence.run_id,
                source_generation=receipt.owner_generation,
                delivery_key=digest(
                    [str(team.id), str(s.task_id), str(actor.request_id), call.call_id]
                ),
            )
        )
        if (
            not row
            or result.get("message_id") != str(row.id)
            or row.state in ("canceled", "review", "expired")
        ):
            raise blocked()
        target = await s.bind(db, team, row.recipient_id, "read")
        await checked_body(db, row, source, target)
    else:
        raise blocked()
    return ToolMessage(content=content, name=call.tool_name, tool_call_id=call.call_id)


async def restore(fence: RunFence, call: ToolDispatch) -> ToolMessage | None:
    async with open_run_session(fence) as db:
        receipt = await db.get(ConversationRunToolReceipt, (fence.run_id, call.storage_id))
        if receipt is None:
            return None
        try:
            s = await runtime_session(db, fence)
            if not s:
                raise blocked()
            message = await verified(db, s, call, receipt)
            if call.tool_name in ("start_team_task", "wait_team_task"):
                await db.commit()
            return message
        except (ContractError, GateRejected, ValueError, TypeError) as exc:
            raise blocked() from exc


async def recovery_results(db: AsyncSession, fence: RunFence) -> frozenset[str]:
    """Only committed team calls matching the original participant may pass takeover."""
    from app.authz.execution_access import Pins
    from app.models.execution_contract import Participant
    from app.models.team import Task, Team

    if fence.contract_version != 1:
        return frozenset()
    ctx = fence.tenant
    run = fence.run_id
    rows = await db.execute(
        select(Task, Participant)
        .join(Participant, Participant.participant_id == Task.participant_id)
        .join(Team, Team.id == Task.team_id)
        .where(
            Participant.run_id == run,
            Participant.request_id == Team.request_id,
            Team.conversation_id == fence.conversation_id,
            Team.closed.is_(False),
            Team.tenant_id == ctx.tenant_id,
            Team.org_id == ctx.org_id,
            Team.user_id == ctx.user_id,
        )
    )
    actors = {task.delegation_id if task.number else None: (task, actor) for task, actor in rows}
    if None not in actors:
        return frozenset()
    pins = {
        t.id: Pins(ctx, fence.pins_for(p.actor_agent_id if t.mode == "delegated" else None))
        for t, p in actors.values()
    }
    allowed = set()
    for receipt, effect in await db.execute(
        select(ConversationRunToolReceipt, Effect)
        .join(
            Attempt,
            (Attempt.run_id == ConversationRunToolReceipt.run_id)
            & (Attempt.storage_id == ConversationRunToolReceipt.tool_call_id),
        )
        .join(Effect, Effect.effect_id == Attempt.effect_id)
        .where(
            ConversationRunToolReceipt.run_id == run,
            ConversationRunToolReceipt.effect_kind == "external_write",
            ConversationRunToolReceipt.status == "completed",
            Effect.state == "completed",
        )
    ):
        if not receipt.result_json or "team_proof" not in receipt.result_json:
            continue
        try:
            invocation = None if effect.item_key == "single" else UUID(effect.item_key)
            if invocation not in actors:
                continue
            task, _ = actors[invocation]
            session = TeamSession(task.team_id, task.id, fence, pins)
            call = ToolDispatch(
                effect.call_id,
                receipt.tool_name,
                receipt.arguments_sha256,
                False,
                delegation_id=invocation,
                logical_digest=effect.args_digest,
                slot=effect.slot_key,
            )
            if call.storage_id != receipt.tool_call_id:
                continue
            await verified(db, session, call, receipt, takeover=True)
            allowed.add(receipt.tool_call_id)
        except (ToolRecoveryBlocked, GateRejected, ContractError, ValueError, TypeError):
            continue
    return frozenset(allowed)
