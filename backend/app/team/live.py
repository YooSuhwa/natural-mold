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

from app.agent_runtime.checkpoint_messages import checkpoint_messages, run_checkpoint
from app.agent_runtime.delegated_child_checkpoint import checked_child_id
from app.agent_runtime.delegated_child_control import active_child
from app.agent_runtime.lease_dispatch_permit import DispatchDeniedError
from app.agent_runtime.model_input_receipt import observe_message_delivery, text_digest
from app.chat_recovery.fence import RunFence, current_run_fence, open_run_session
from app.models.team import Delivery, Message
from app.services.execution_contract.identity import ContractError
from app.team.access import clock, deny
from app.team.delivery import pending
from app.team.runtime import runtime_session
from app.team.tools import TeamTool
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY


async def claim_next(fence: RunFence) -> dict[UUID, str]:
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
        if session.activation:
            from app.team.activation import dispatch

            return await dispatch(db, session, team, receiver)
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
        ids = await db.scalars(
            select(Message.id)
            .where(
                Message.team_id == team.id,
                Message.recipient_id == session.task_id,
                Message.state.in_(("next", "hold")),
                Message.read_at.is_(None),
                Message.expires_at > await clock(db),
            )
            .order_by(Message.sequence)
            .limit(100)
        )
        items: dict[UUID, str] = {}
        rows = []
        for mid in ids:
            _, _, row, _, body = await pending(db, session, mid, batch=frozenset(items))
            items[mid] = body
            rows.append(row)
        for row in rows:
            row.consuming_run_id = fence.run_id
            row.consuming_generation = fence.generation
            row.state = "inflight"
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
                row.state = "review"
                row.version += 1
                continue
            row.model_output_id = output
            row.model_event_id = uuid5(physical, "moldy/spend/0")
        await db.commit()


async def confirm_saved(fence: RunFence) -> None:
    child = active_child()
    cfg = get_config().get("configurable", {})
    saver = cfg.get(CONFIG_KEY_CHECKPOINTER)
    if not isinstance(saver, BaseCheckpointSaver):
        return
    async with open_run_session(fence) as db:
        session = await runtime_session(db, fence)
        if not session:
            return
        _, receiver = await session.begin(db)
        rows = (
            await db.scalars(
                select(Message)
                .filter_by(
                    team_id=session.team_id,
                    recipient_id=session.task_id,
                    state="inflight",
                    consuming_run_id=fence.run_id,
                    consuming_generation=fence.generation,
                )
                .where(Message.model_output_id.is_not(None))
            )
        ).all()
        if not rows:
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
        outputs = {
            m.id for m in await checkpoint_messages(saver, saved) if isinstance(m, AIMessage)
        }
        for row in rows:
            if row.model_output_id in outputs:
                if session.activation == row.id or (
                    receiver.task.waiting_for and row.question_id == receiver.task.waiting_for
                ):
                    receipt = await db.scalar(
                        select(Delivery)
                        .filter_by(
                            team_id=session.team_id,
                            task_id=session.task_id,
                            message_id=row.id,
                            run_id=fence.run_id,
                            generation=fence.generation,
                            active=True,
                            state="dispatched",
                        )
                        .with_for_update()
                    )
                    if not receipt:
                        raise deny()
                    receipt.active = False
                    receipt.state = "consumed"
                    if not session.activation:
                        receiver.task.waiting_for = None
                        receiver.task.interrupt = None
                        receiver.task.state = "running"
                        receiver.task.checkpoint = saved.checkpoint["id"]
                row.state = "consumed"
                row.read_at = await clock(db)
                row.consuming_checkpoint = saved.checkpoint["id"]
                row.version += 1
        await db.commit()


class TeamModelMiddleware(AgentMiddleware[Any, Any, Any]):
    def __init__(self, permit: Callable[[], AbstractAsyncContextManager[None]] = nullcontext):
        self.permit = permit

    async def awrap_model_call(self, request: ModelRequest, handler: Any) -> ModelResponse:
        fence = current_run_fence()
        if not fence or fence.contract_version != 1:
            return await handler(
                request.override(tools=[t for t in request.tools if not isinstance(t, TeamTool)])
            )
        try:
            async with self.permit():
                items = await claim_next(fence)
        except (ContractError, DispatchDeniedError) as exc:
            from app.chat_recovery.fence import ExecutionPermissionChanged
            from app.models.conversation_run import ConversationRun
            from app.team.parking import RESUME

            async with open_run_session(fence) as db:
                run = await db.get(ConversationRun, fence.run_id)
                if run and {RESUME, "team_question_start"}.intersection(run.metadata_json or {}):
                    raise ExecutionPermissionChanged("Team reply unavailable") from exc
            return await handler(
                request.override(tools=[t for t in request.tools if not isinstance(t, TeamTool)])
            )
        if not items:
            return await handler(request)
        incoming = []
        expected = {}
        for mid, body in items.items():
            message_id = str(uuid5(mid, "team.input"))
            incoming.append(HumanMessage(content=body, id=message_id))
            expected[message_id] = (str(mid), text_digest(body))
        runs: dict[str, UUID] = {}
        response, matched = await observe_message_delivery(
            request.override(messages=[*request.messages, *incoming]),
            handler,
            expected,
            physical_runs=runs,
        )
        output = next(iter(matched)) if len(matched) == 1 else None
        physical = runs.get(output) if output else None
        delivered = {UUID(i) for i in matched[output]} if output and physical else set()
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
