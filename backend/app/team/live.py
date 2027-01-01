"""Deliver to an already scheduled model step without creating a second charge."""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, nullcontext
from typing import Any
from uuid import UUID, uuid5

from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.config import get_config
from langgraph.constants import CONFIG_KEY_CHECKPOINTER
from langgraph.runtime import Runtime
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.delegated_child_checkpoint import saved_answers
from app.agent_runtime.delegated_child_control import active_child, current_delegation_id
from app.agent_runtime.lease_dispatch_permit import DispatchDeniedError
from app.agent_runtime.model_input_receipt import observe_message_delivery, text_digest
from app.agent_runtime.runtime.placed_context import branch, put_in, still_told
from app.chat_recovery.fence import RunFence, current_run_fence, open_run_session
from app.guardrails.history import is_block_notice, refused_answers
from app.models.team import Delivery, Message, Task, Team
from app.services.execution_contract.identity import ContractError
from app.team.access import clock, deny, owner
from app.team.delivery import dispatch_batch, pending, shown, shown_name
from app.team.messages import TeamSession
from app.team.model_budget import team_input
from app.team.runtime import runtime_session
from app.team.tools import TeamTool

type History = dict[str | None, list[HumanMessage]]


def team_message(mid: UUID, body: str) -> HumanMessage:
    return HumanMessage(content=body, id=str(uuid5(mid, "team.input")))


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
        await check_context(
            db, session.fence.tenant, team, consumer=session.task_id, active=session.fence
        )
    return ids


async def restore_inputs(
    db: AsyncSession,
    fence: RunFence,
    team: Team,
    receiver: UUID,
    history: History,
    without: frozenset[UUID] = frozenset(),
) -> None:
    """Put what ``receiver`` read back in front of the answer that first saw it.

    Nothing is delivered a second time. The words are those of the first request.
    ``without``: what the chat leaves out (``withdrawn``), with the answers that read it.
    """
    from app.team.context import check_context

    rows = (
        await db.scalars(
            select(Message)
            .filter_by(
                **owner(fence.tenant), team_id=team.id, recipient_id=receiver, state="consumed"
            )
            .where(Message.model_output_id.in_(history.keys()))
            .order_by(Message.sequence)
        )
    ).all()
    if not rows:
        return
    people = await check_context(
        db, fence.tenant, team, consumer=receiver, active=fence, without=without
    )
    names = {
        member: await shown_name(db, people[member], people[receiver])
        for member in {receiver, *(row.sender_id for row in rows)}
    }
    for row in rows:
        body = shown(row, names[row.sender_id], names[receiver])
        history[row.model_output_id].append(team_message(row.id, body))


async def restore_chat_inputs(
    fence: RunFence, history: History, delegation: UUID | None = None
) -> None:
    """The same for the agent that this chat belongs to, or for the subagent of ``delegation``,
    whichever run read the messages.

    A team whose messages may not be read any more is left out. An answer that read one of those
    and is still here stops the run.
    """
    from app.authz.execution_lock_cursor import ExecutionProofError
    from app.chat_recovery.fence import ExecutionPermissionChanged
    from app.team.context import authorize_conversations

    ctx = fence.tenant
    reader = Task.mode.in_(("root", "independent"))
    if delegation:
        reader = Task.delegation_id == delegation
    readers = select(Message.recipient_id).where(Message.model_output_id.in_(history.keys()))
    async with open_run_session(fence) as db:
        if fence.withdrawn and await db.scalar(
            select(Message.id)
            .where(Message.id.in_(fence.withdrawn), Message.model_output_id.in_(history.keys()))
            .limit(1)
        ):
            raise ExecutionPermissionChanged("Team input permission changed")
        teams = (
            await db.execute(
                select(Team, Task.id)
                .join(Task, Task.team_id == Team.id)
                .filter_by(**owner(ctx), conversation_id=fence.conversation_id)
                .where(reader, Task.id.in_(readers))
                .order_by(Team.id)
            )
        ).all()
        try:
            await authorize_conversations(db, ctx, [team for team, _ in teams])
        except (ContractError, ExecutionProofError):
            return
        for team, receiver in teams:
            try:
                await restore_inputs(db, fence, team, receiver, history, fence.withdrawn)
            except (ContractError, ExecutionProofError):
                continue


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
    history: History | None = None,
) -> dict[UUID, str]:
    """``history``: the answers of a split member, to fill with what it read before each of
    them."""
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
        if history:
            await restore_inputs(db, fence, team, session.task_id, history)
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
    fence: RunFence,
    mids: set[UUID],
    output: str | None,
    physical: UUID | None,
    *,
    answered: bool = True,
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

                await close_delivery(db, row, "review", answered=answered)
                continue
            row.model_output_id = output
            row.model_event_id = uuid5(physical, "moldy/spend/0")
        await db.commit()


async def confirm_saved(fence: RunFence) -> None:
    """Release the run lock before saver I/O, then fence and match the entire batch again.

    The worker that asked may have died in between, so this looks at the whole run.
    """
    from app.team.lifecycle import mark_read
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
        )
        batch = {
            row.id: (row.version, row.model_output_id, row.model_event_id)
            for row in await db.scalars(inflight)
        }
        if not batch or any(not output or not event for _, output, event in batch.values()):
            return
    saved = await saved_answers(
        saver,
        fence.conversation_id,
        fence.run_id,
        fence.tenant.tenant_id,
        (child.namespace, child.tool_call_id) if child else None,
    )
    if not saved or not all(output in saved[1] for _, output, _ in batch.values()):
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
        await mark_read(db, rows, receipt, receiver.task, saved[0])
        await db.commit()


def _with_read(request: ModelRequest, history: History) -> ModelRequest:
    read = [(answer, messages) for answer, messages in history.items() if messages]
    return put_in(request, still_told(request, read))


class TeamModelMiddleware(AgentMiddleware[Any, Any, Any]):
    """The retry layer of an ordinary run is outside this one, so a request that is sent again
    comes back here in the same step. Its messages are claimed only once.

    A run whose agent has other tools but none for its team gets nothing new, and keeps what the
    agent read in earlier runs of the chat.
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
        refused = refused_answers(branch(request))
        history: History = {
            message.id: []
            for message in branch(request)
            if isinstance(message, AIMessage) and message.id and message.id not in refused
        }
        if not split and history:
            await restore_chat_inputs(fence, history, current_delegation_id())
        if request.tools and not any(isinstance(t, TeamTool) for t in request.tools):
            return await handler(_with_read(request, history))
        try:
            async with self.permit():
                questions: set[UUID] = set()
                step = get_config().get("metadata", {})["langgraph_checkpoint_ns"]
                items = await claim_next(
                    fence,
                    sent=self._sent[1] if self._sent and self._sent[0] == step else None,
                    questions=questions,
                    expected_question=expected_question,
                    history=history if split else None,
                )
                self._sent = step, items
                if expected_question and expected_question not in items:
                    raise deny()
                if not split and not items and not questions and request.tool_choice is None:
                    from app.team.split_wait import decision_wait

                    waiting = await decision_wait(fence, request)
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
            return await handler(_with_read(request, history))
        request = _with_read(request, history)
        if waiting:
            from app.team.split_wait import required_wait

            return await required_wait(request, handler, waiting)
        if not items:
            return await handler(request)
        incoming = []
        expected = {}
        for mid, body in items.items():
            message = team_message(mid, body)
            incoming.append(message)
            expected[str(message.id)] = (str(mid), text_digest(body))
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
                answered = not all(is_block_notice(message) for message in response.result)
                await observe_output(fence, unclear, None, None, answered=answered)
        return response

    async def aafter_model(self, state: AgentState, runtime: Runtime) -> None:
        fence = current_run_fence()
        if fence and fence.contract_version == 1:
            try:
                async with self.permit():
                    await confirm_saved(fence)
            except (ContractError, DispatchDeniedError):
                return
