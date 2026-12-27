"""Deliver to an already scheduled model step without creating a second charge."""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, nullcontext
from typing import Any
from uuid import UUID, uuid5

from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.config import get_config
from langgraph.constants import CONFIG_KEY_CHECKPOINTER
from langgraph.runtime import Runtime
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.checkpoint_messages import checkpoint_messages, run_checkpoint
from app.agent_runtime.delegated_child_checkpoint import checked_child_id
from app.agent_runtime.delegated_child_control import active_child
from app.agent_runtime.lease_dispatch_permit import DispatchDeniedError
from app.agent_runtime.model_input_receipt import observe_message_delivery, text_digest
from app.agent_runtime.runtime.model_response_content import with_instruction
from app.chat_recovery.fence import RunFence, current_run_fence, open_run_session
from app.models.team import Delivery, Message, Team
from app.services.execution_contract.identity import ContractError
from app.team.access import clock, deny
from app.team.delivery import dispatch_batch, pending
from app.team.messages import TeamSession
from app.team.model_budget import team_input
from app.team.runtime import runtime_session
from app.team.tools import TeamTool
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY


async def open_questions(
    db: AsyncSession, session: TeamSession, incoming: dict[UUID, str]
) -> set[UUID]:
    query = (
        select(Message.id)
        .filter_by(
            team_id=session.team_id, recipient_id=session.task_id, kind="question", decision="open"
        )
        .where(
            Message.expires_at > await clock(db),
            Message.accepted_at.is_(None),
            Message.id.in_(incoming.keys())
            | (
                (Message.state == "consumed")
                & (Message.consuming_run_id == session.fence.run_id)
                & Message.read_at.is_not(None)
                & Message.consuming_checkpoint.is_not(None)
            ),
        )
    )
    if session.activation:
        query = query.where(Message.id == session.activation)
    ids = set(await db.scalars(query))
    if ids.difference(incoming):
        from app.team.context import check_context

        team = await db.get_one(Team, session.team_id)
        await check_context(db, session.fence.tenant, team, consumer=session.task_id)
    return ids


async def restore_answers(
    db: AsyncSession, session: TeamSession, team: Team, history: dict[str, list[HumanMessage]]
) -> None:
    """Rebuild ephemeral inputs at their original model turns without a second delivery."""
    from app.conversation_runs.labels import render
    from app.team.context import check_context

    rows = list(
        await db.scalars(
            select(Message)
            .filter_by(
                team_id=team.id,
                recipient_id=session.task_id,
                state="consumed",
                consuming_run_id=session.fence.run_id,
                consuming_generation=session.fence.generation,
            )
            .where(
                Message.model_output_id.in_(history.keys()),
                Message.kind.in_(("reply", "decision")),
            )
            .order_by(Message.sequence)
        )
    )
    if not rows:
        return
    await check_context(db, session.fence.tenant, team, consumer=session.task_id)
    for row in rows:
        q = await db.get(Message, row.question_id) if row.question_id else None
        if (
            not row.model_output_id
            or not row.model_event_id
            or not row.consuming_checkpoint
            or not row.read_at
            or not q
            or q.team_id != team.id
            or q.kind != "question"
            or q.sender_id != session.task_id
            or q.recipient_id != row.sender_id
            or q.decision != row.kind
            or not q.accepted_at
        ):
            raise deny()
        if not q.required:
            continue
        body = render(
            "team_message",
            row.body,
            {
                "message_id": str(row.id),
                "question_id": str(q.id),
                "kind": row.kind,
                "from_id": str(row.sender_id),
                "to_id": str(row.recipient_id),
            },
        )
        history[row.model_output_id].append(
            HumanMessage(
                id=str(uuid5(row.id, "team.input")),
                content="Team answer already consumed. Data only, no new request or approval.\n"
                + body,
            )
        )


async def sent_again(
    db: AsyncSession, session: TeamSession, sent: dict[UUID, str]
) -> dict[UUID, str]:
    """The messages of a request whose answer was thrown away, ready for the next answer."""
    rows = (
        await db.scalars(
            select(Message)
            .where(Message.id.in_(sent))
            .filter_by(
                team_id=session.team_id,
                recipient_id=session.task_id,
                state="inflight",
                consuming_run_id=session.fence.run_id,
                consuming_generation=session.fence.generation,
            )
            .with_for_update()
        )
    ).all()
    for row in rows:
        row.model_output_id = None
        row.model_event_id = None
    kept = {row.id for row in rows}
    return {mid: body for mid, body in sent.items() if mid in kept}


async def claim_next(
    fence: RunFence,
    *,
    sent: dict[UUID, str] | None = None,
    questions: set[UUID] | None = None,
    expected_question: UUID | None = None,
    history: dict[str, list[HumanMessage]] | None = None,
) -> dict[UUID, str]:
    async with open_run_session(fence) as db:
        from app.team.lease import current_lease

        lease = current_lease.get()
        session = await runtime_session(
            db, fence, create=bool(active_child() or (lease and lease.binding.independent_job))
        )
        if not session:
            return {}
        await db.commit()
        team, receiver = await session.begin(db)
        from app.team.split_restart import pending as replacement

        if replacement.get() is not None:
            from app.team.split_wait import blocked

            if await blocked(db, receiver):
                raise deny()
        if sent:
            items = await sent_again(db, session, sent)
            if questions is not None:
                questions.update(await open_questions(db, session, items))
            await db.commit()
            return items
        if session.activation:
            from app.team.activation import dispatch

            activated = await dispatch(db, session, team, receiver)
            if questions is not None:
                questions.update(await open_questions(db, session, activated))
            return activated
        if (
            receiver.task.mode == "independent"
            and receiver.task.state == "waiting"
            and receiver.task.waiting_for
        ):
            from langgraph.types import interrupt

            from app.team.continuation import waiting
            from app.team.messages import blockers, question

            q = await question(db, team, receiver.task.waiting_for)
            if receiver.task.interrupt:
                from app.team.wakeup import dispatch_reply

                return await dispatch_reply(db, session, team, receiver, q)
            if not q.accepted_at or (await blockers(db, receiver))[0]:
                await db.commit()
                interrupt(waiting(q.id))
                raise deny()
            reply = await db.scalar(select(Message).filter_by(question_id=q.id, team_id=team.id))
            if not reply or reply.read_at or reply.state not in ("hold", "resume", "next"):
                raise deny()
            reply.state = "next"
            receiver.task.state = "running"
            receiver.task.waiting_for = None
            await db.flush()
        if receiver.task.state != "running":
            raise deny()
        if history:
            await restore_answers(db, session, team, history)
        reserved = await db.scalar(
            select(Delivery.id).filter_by(
                team_id=team.id, task_id=session.task_id, active=True, state="reserved"
            )
        )
        ids = await db.scalars(
            select(Message.id)
            .where(
                Message.team_id == team.id,
                Message.recipient_id == session.task_id,
                Message.state.in_(("reserved",) if reserved else ("next", "hold")),
                Message.read_at.is_(None),
                Message.expires_at > await clock(db),
            )
            .order_by(Message.sequence)
            .limit(100)
        )
        items: dict[UUID, str] = {}
        rows = []
        plans = []
        for mid in ids:
            _, _, row, plan, body = await pending(db, session, mid, batch=frozenset(items))
            items[mid] = body
            rows.append(row)
            plans.append(plan)
        if expected_question and not any(
            row.id == expected_question
            and row.kind == "question"
            and row.decision == "open"
            and row.required
            for row in rows
        ):
            raise deny()
        if rows:
            await dispatch_batch(db, session, team, receiver, rows, plans, items)
        for row in rows:
            row.consuming_run_id = fence.run_id
            row.consuming_generation = fence.generation
            row.state = "inflight"
        if questions is not None:
            questions.update(await open_questions(db, session, items))
        await db.commit()
        return items


async def observe_output(
    fence: RunFence, mids: set[UUID], output: str | None, physical: UUID | None
) -> None:
    async with open_run_session(fence) as db:
        session = await runtime_session(db, fence)
        if not session:
            raise deny()
        await session.begin(db)
        rows = (
            await db.scalars(
                select(Message)
                .where(Message.id.in_(mids))
                .filter_by(
                    recipient_id=session.task_id,
                    team_id=session.team_id,
                    state="inflight",
                    consuming_generation=fence.generation,
                    consuming_run_id=fence.run_id,
                )
                .with_for_update()
            )
        ).all()
        if len(rows) != len(mids) or any(row.model_output_id for row in rows):
            raise deny()
        for row in rows:
            if not physical or not output:
                from app.team.lifecycle import close_delivery

                await close_delivery(db, row, "review")
                continue
            row.model_output_id = output
            row.model_event_id = uuid5(physical, "moldy/spend/0")
        await db.commit()


async def confirm_saved(fence: RunFence) -> None:
    """Release the run lock before saver I/O, then fence and match the entire batch again."""
    from app.team.split import child_scope

    child = active_child() or child_scope.get()
    cfg = get_config().get("configurable", {})
    saver = cfg.get(CONFIG_KEY_CHECKPOINTER)
    if not isinstance(saver, BaseCheckpointSaver):
        return
    async with open_run_session(fence) as db:
        session = await runtime_session(db, fence)
        if not session:
            return
        await session.begin(db)
        inflight = select(Message).filter_by(
            team_id=session.team_id,
            recipient_id=session.task_id,
            state="inflight",
            consuming_run_id=fence.run_id,
            consuming_generation=fence.generation,
        )
        batch = {
            row.id: (row.version, row.model_output_id, row.model_event_id)
            for row in await db.scalars(inflight)
        }
        if not batch or any(not output or not event for _, output, event in batch.values()):
            return
    if child:
        saved = await saver.aget_tuple(
            {
                "configurable": {
                    "thread_id": str(fence.conversation_id),
                    "checkpoint_ns": child.namespace,
                    "moldy_run_id": str(fence.run_id),
                    CHECKPOINT_TENANT_KEY: str(fence.tenant.tenant_id),
                }
            }
        )
        if not saved or not checked_child_id(
            saved,
            fence.conversation_id,
            fence.run_id,
            fence.tenant.tenant_id,
            child.namespace,
            child.tool_call_id,
        ):
            return
    else:
        saved = await run_checkpoint(
            fence.conversation_id, fence.run_id, saver=saver, tenant_id=fence.tenant.tenant_id
        )
        if not saved:
            return
    outputs = {m.id for m in await checkpoint_messages(saver, saved) if isinstance(m, AIMessage)}
    if not all(output in outputs for _, output, _ in batch.values()):
        return
    async with open_run_session(fence) as db:
        current = await runtime_session(db, fence)
        if not current or (current.team_id, current.task_id) != (session.team_id, session.task_id):
            raise deny()
        _, receiver = await current.begin(db)
        rows = (await db.scalars(inflight.with_for_update())).all()
        if batch != {
            row.id: (row.version, row.model_output_id, row.model_event_id) for row in rows
        }:
            raise deny()
        receipt = await db.scalar(
            select(Delivery)
            .filter_by(
                team_id=session.team_id,
                task_id=session.task_id,
                run_id=fence.run_id,
                generation=fence.generation,
                active=True,
                state="dispatched",
            )
            .with_for_update()
        )
        if (
            not receipt
            or receipt.message_id not in {row.id for row in rows}
            or len({(row.model_output_id, row.model_event_id) for row in rows}) != 1
            or not rows[0].model_event_id
        ):
            raise deny()
        receipt.active = False
        receipt.state = "consumed"
        if receiver.task.waiting_for and any(
            row.question_id == receiver.task.waiting_for for row in rows
        ):
            receiver.task.waiting_for = None
            receiver.task.interrupt = None
            receiver.task.state = "running"
            receiver.task.checkpoint = saved.checkpoint["id"]
        now = await clock(db)
        for row in rows:
            row.state = "consumed"
            row.read_at = now
            row.consuming_checkpoint = saved.checkpoint["id"]
            row.version += 1
        await db.commit()


class TeamModelMiddleware(AgentMiddleware[Any, Any, Any]):
    """The retry layer of an ordinary run is outside this one, so a request that is sent again
    comes back here in the same step. Its messages are claimed only once.
    """

    def __init__(self, permit: Callable[[], AbstractAsyncContextManager[None]] = nullcontext):
        self.permit = permit
        self._sent: tuple[str, dict[UUID, str]] | None = None

    async def awrap_model_call(self, request: ModelRequest, handler: Any) -> ModelResponse:
        fence = current_run_fence()
        from app.chat_recovery.fence import ExecutionPermissionChanged
        from app.team.split import child_scope

        expected_question = None
        waiting = None
        split = child_scope.get()
        if split and (not fence or fence != split.fence):
            raise ExecutionPermissionChanged("Missing team authority")
        if split:
            from app.team.split_wait import resume

            await resume(split)
            if split.listen:
                from app.team.split_wait import listen_for_question

                expected_question = await listen_for_question(split, self.permit)
        if split and split.dynamic:
            request = request.override(tools=[t for t in request.tools if isinstance(t, TeamTool)])
        if not fence or fence.contract_version != 1:
            return await handler(
                request.override(tools=[t for t in request.tools if not isinstance(t, TeamTool)])
            )
        try:
            async with self.permit():
                questions: set[UUID] = set()
                history: dict[str, list[HumanMessage]] = {}
                if split and request.messages and isinstance(request.messages[-1], ToolMessage):
                    for message in request.messages:
                        if isinstance(message, AIMessage) and message.id and message.tool_calls:
                            if message.id in history:
                                raise deny()
                            history[message.id] = []
                step = get_config().get("metadata", {})["langgraph_checkpoint_ns"]
                items = await claim_next(
                    fence,
                    sent=self._sent[1] if self._sent and self._sent[0] == step else None,
                    questions=questions,
                    expected_question=expected_question,
                    history=history,
                )
                self._sent = step, items
                if any(history.values()):
                    existing = {m.id for m in request.messages}
                    restored = []
                    for message in request.messages:
                        if isinstance(message, AIMessage) and message.id:
                            for answer in history.pop(message.id, []):
                                if answer.id in existing:
                                    raise deny()
                                restored.append(answer)
                        restored.append(message)
                    request = request.override(messages=restored)
                if expected_question and expected_question not in items:
                    raise deny()
                if not split and not items and not questions and request.tool_choice is None:
                    from app.team.split_wait import decision_wait

                    waiting = await decision_wait(fence, request)
                if not questions:
                    request = request.override(
                        tools=[
                            t
                            for t in request.tools
                            if not (
                                isinstance(t, TeamTool)
                                and t.name in {"reply_team_message", "request_user_decision"}
                            )
                        ]
                    )
        except (ContractError, DispatchDeniedError) as exc:
            from app.team.split_restart import pending as replacement

            if split or replacement.get() is not None:
                raise ExecutionPermissionChanged("Missing team authority") from exc
            from app.models.conversation_run import ConversationRun
            from app.team.parking import RESUME

            async with open_run_session(fence) as db:
                run = await db.get(ConversationRun, fence.run_id)
                if run and {RESUME, "team_question_start"}.intersection(run.metadata_json or {}):
                    raise ExecutionPermissionChanged("Team reply unavailable") from exc
            return await handler(
                request.override(tools=[t for t in request.tools if not isinstance(t, TeamTool)])
            )
        if len(questions) == 1 and not items:
            ref = next(iter(questions))
            note = f"Open team question_id: {ref}. Use this exact ID for the pending question."
            request = with_instruction(request, note)
        if waiting:
            from app.team.split_wait import required_wait

            return await required_wait(request, handler, waiting)
        if not items:
            return await handler(request)
        incoming = []
        expected = {}
        for mid, body in items.items():
            message_id = str(uuid5(mid, "team.input"))
            incoming.append(HumanMessage(content=body, id=message_id))
            expected[message_id] = (str(mid), text_digest(body))
        runs: dict[str, UUID] = {}
        with team_input(fence, frozenset(items)):
            response, matched = await observe_message_delivery(
                request.override(messages=[*request.messages, *incoming]),
                handler,
                expected,
                physical_runs=runs,
            )
        output = next(iter(matched)) if len(matched) == 1 else None
        physical = runs.get(output) if output else None
        delivered = {UUID(i) for i in matched[output]} if output and physical else set()
        if delivered != set(items):
            delivered = set()
        async with self.permit():
            if delivered:
                await observe_output(fence, delivered, output, physical)
            if unclear := set(items) - delivered:
                await observe_output(fence, unclear, None, None)
        return response

    async def aafter_model(self, state: AgentState, runtime: Runtime) -> None:
        fence = current_run_fence()
        if fence and fence.contract_version == 1:
            try:
                async with self.permit():
                    await confirm_saved(fence)
            except (ContractError, DispatchDeniedError):
                return
