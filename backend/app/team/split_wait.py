"""Park only the assignment. Parent and peer tools must stay able to answer."""

import asyncio
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime.model_response_content import skipped_tool, with_instruction
from app.async_tasks.slots import split_slot_available
from app.authz.execution_access import utc
from app.chat_recovery.fence import open_run_session
from app.models.team import Message, Task
from app.team.access import clock, deny, resolve, stored_pins
from app.team.messages import TeamSession, blockers, question, register_wait
from app.team.split import WAIT, Launch, locked, retry_slot
from app.team.split_proof import seal


async def park(db: AsyncSession, s: TeamSession, item: Launch, q: Message) -> bool:
    team, root, row, attempt = await locked(db, s.fence, s.team_id, item.key, item.lease)
    sender = await s.bind(db, team, s.task_id, "send")
    target = await s.bind(db, team, q.recipient_id, "read")
    if (
        row.state != "running"
        or attempt.state != "executing"
        or item.delegation != sender.task.delegation_id
        or sender.task.waiting_for
        or target.task.mode not in ("root", "dynamic", "delegated")
        or q.state != "next"
    ):
        raise deny()
    if await register_wait(db, s, q.id, checkpoint=item.namespace) != "waiting":
        raise deny()
    sender.task.state = "running"
    row.state = attempt.state = "waiting"
    attempt.authority_digest = seal(row, attempt, item.lease.digest)
    await db.flush()
    return q.recipient_id == root.task.id


async def try_resume(item: Launch, qid: UUID) -> bool:
    async with open_run_session(item.fence) as db:
        team, root, row, attempt = await locked(db, item.fence, item.team_id, item.key, item.lease)
        q = await question(db, team, qid)
        ctx = item.fence.tenant
        sender = await resolve(
            db, team, q.sender_id, await stored_pins(db, ctx, team, q.sender_id), "send"
        )
        if (
            row.state != "waiting"
            or attempt.state != "waiting"
            or sender.task.delegation_id != item.delegation
            or sender.task.waiting_for != qid
            or utc(q.consume_before or q.expires_at) <= await clock(db)
            or q.decision not in ("open", "user", "reply", "decision", "skip")
        ):
            raise deny()
        if not q.accepted_at or await blocked(db, root):
            return False
        reply = await db.scalar(
            select(Message).filter_by(
                team_id=team.id,
                question_id=q.id,
                recipient_id=q.sender_id,
                sender_id=q.recipient_id,
            )
        )
        if not reply or reply.read_at or reply.state not in ("next", "hold"):
            raise deny()
        if not await split_slot_available(db, ctx, team.conversation_id):
            return False
        row.state = "running"
        attempt.state = "executing"
        attempt.authority_digest = seal(row, attempt, item.lease.digest)
        await db.commit()
        return True


async def resume(item: Launch) -> None:
    if qid := item.question:
        if not item.continuing:
            from app.team.split_checkpoint import remember_pause

            await remember_pause(item, qid)
        async with asyncio.timeout(300):
            while not await try_resume(item, qid):
                await retry_slot(item)
        item.question = None
        item.ready.clear()
        item.notify.clear()


async def waiting_id(db: AsyncSession, team: UUID, delegation: UUID) -> str:
    qid = await db.scalar(
        select(Task.waiting_for).filter_by(team_id=team, delegation_id=delegation)
    )
    if not qid:
        raise deny()
    return str(qid)


async def wait_for_progress(target: Launch, workers: dict[UUID, Launch]) -> None:
    events = [target.ready, *(item.notify for item in workers.values() if item is not target)]
    tasks = [asyncio.create_task(event.wait()) for event in events]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def blocked(db, root) -> bool:
    from app.models.approval_request import ApprovalRequest
    from app.models.tool_connection_wait import ACTIVE, ToolConnectionWait

    run = root.run
    now = await clock(db)
    waiting = False
    for approval in await db.scalars(
        select(ApprovalRequest).filter_by(run_id=run.id).with_for_update()
    ):
        if (
            approval.tenant_id != run.tenant_id
            or approval.org_id != run.org_id
            or approval.conversation_id != run.conversation_id
            or approval.subject_user_id != run.user_id
            or approval.agent_id != run.agent_id
            or approval.decider_user_id != run.user_id
            or approval.resumed_run_id
            or approval.kind != "tool"
            or approval.source not in ("chat", "subagent")
        ):
            raise deny()
        if approval.status == "pending" and utc(approval.expires_at) > now:
            waiting = True
        elif (
            approval.status != "approved"
            or approval.decided_by != approval.decider_user_id
            or approval.decision_no != 1
            or not approval.decisions
            or any(action != "approve" for action in approval.decisions)
            or approval.channel not in ("chat", "inbox")
            or not approval.decided_at
            or utc(approval.decided_at) >= utc(approval.expires_at)
            or approval.edited_args_digest
        ):
            raise deny()
    for wait in await db.scalars(
        select(ToolConnectionWait).filter_by(source_run_id=run.id).with_for_update()
    ):
        if (
            wait.conversation_id != run.conversation_id
            or wait.tenant_id != run.tenant_id
            or wait.org_id != run.org_id
            or wait.user_id != run.user_id
            or wait.agent_id != run.agent_id
            or wait.target_kind != "checkpoint"
            or wait.continuation_input_id
            or wait.continuation_run_id
        ):
            raise deny()
        if wait.status in ACTIVE and utc(wait.expires_at) > now:
            waiting = True
        elif wait.status != "released" or wait.continuation != "awaiting_other_slots":
            raise deny()
    return waiting or (await blockers(db, root))[0]


async def listen_for_question(item: Launch, permit) -> UUID:
    """Join before the first model step and leave the slot available to the asker."""
    from app.agent_runtime.prepared_run_registry import get_prepared_run_registry
    from app.async_tasks.slots import release
    from app.team.runtime import runtime_session
    from app.team.split_checkpoint import paused_proof

    lease = get_prepared_run_registry().acquire(
        item.lease.binding, token=item.lease.token, digest=item.lease.digest
    )
    proof = await paused_proof(lease.checkpointer, item, None)
    ctx = item.fence.tenant
    async with permit(), open_run_session(item.fence) as db:
        session = await runtime_session(db, item.fence, create=True)
        if not session:
            raise deny()
        team, source = await session.begin(db)
        _, _, row, attempt = await locked(db, item.fence, item.team_id, item.key, item.lease)
        if (
            row.state != "running"
            or attempt.state != "executing"
            or not source.policy.team_peer
            or not source.task.team_peer
            or source.task.delegation_id != item.delegation
        ):
            raise deny()
        row.state = "queued"
        attempt.checkpoint = proof
        attempt.authority_digest = seal(row, attempt, item.lease.digest)
        await db.flush()
        await release(db, ctx, team.conversation_id)
        await db.commit()
    async with asyncio.timeout(90):
        while True:
            async with open_run_session(item.fence) as db:
                team, root, row, attempt = await locked(
                    db, item.fence, item.team_id, item.key, item.lease
                )
                if row.state != "queued" or attempt.state != "executing":
                    raise deny()
                source = await session.bind(db, team, session.task_id, "read")
                if not source.policy.team_peer or not source.task.team_peer:
                    raise deny()
                question_id = await db.scalar(
                    select(Message.id)
                    .filter_by(
                        team_id=team.id,
                        recipient_id=session.task_id,
                        kind="question",
                        decision="open",
                        state="next",
                        required=True,
                    )
                    .where(Message.expires_at > await clock(db))
                    .order_by(Message.sequence)
                    .limit(1)
                )
                if (
                    question_id
                    and not await blocked(db, root)
                    and await split_slot_available(db, ctx, team.conversation_id)
                ):
                    row.state = "running"
                    attempt.checkpoint = None
                    attempt.authority_digest = seal(row, attempt, item.lease.digest)
                    await db.commit()
                    item.listen = item.continuing = False
                    return question_id
            await asyncio.sleep(0.5)


class TeamWaitSkippedError(RuntimeError):
    """The model twice did something else where the run had to wait for its subagent."""

    code = "team_wait_skipped"

    def __init__(self) -> None:
        super().__init__("모델이 하위 에이전트의 결과를 기다리지 않아 실행을 멈췄습니다.")


async def required_wait(request, handler, task_id: UUID):
    """Require the wait tool: any other answer can end the run without the task's result."""
    request = request.override(tool_choice=WAIT)
    response = await handler(request)
    if not skipped_tool(response, WAIT):
        return response
    request = request.override(tools=[t for t in request.tools if getattr(t, "name", None) == WAIT])
    response = await handler(with_instruction(request, f"Call {WAIT} now with task_id {task_id}."))
    if skipped_tool(response, WAIT):
        raise TeamWaitSkippedError
    return response


async def decision_wait(fence, request) -> UUID | None:
    """The task to wait for in the step that follows a committed referral to the user."""
    import json

    from langchain_core.messages import ToolMessage

    from app.models.conversation_run import ConversationRunToolReceipt
    from app.models.team import Split
    from app.team.tools import TeamTool

    if not request.messages or not isinstance(last := request.messages[-1], ToolMessage):
        return None
    if (
        last.name != "request_user_decision"
        or last.status != "success"
        or not isinstance(last.content, str)
        or not any(type(t) is TeamTool and t.name == "wait_team_task" for t in request.tools)
    ):
        return None
    async with open_run_session(fence) as db:
        receipt = await db.get(ConversationRunToolReceipt, (fence.run_id, last.tool_call_id))
        if (
            not receipt
            or receipt.status != "completed"
            or receipt.tool_name != last.name
            or receipt.owner_generation != fence.generation
            or receipt.tenant_id != fence.tenant.tenant_id
            or receipt.org_id != fence.tenant.org_id
            or not (data := receipt.result_json)
            or not data.get("team_proof")
            or data.get("content") != last.content
        ):
            return None
        result = json.loads(last.content)
        if result.get("next_tool") != "wait_team_task" or result.get("status") != "user_decision":
            return None
        item = await db.get(Split, UUID(result["task_id"]))
        if item and item.run_id == fence.run_id and item.state in ("waiting", "running", "done"):
            return item.id
        return None
