"""Prepared participants bound to one start, one authority generation and one result."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.prepared_run_registry import get_prepared_run_registry
from app.agent_runtime.runtime_config import PreparedRunLease
from app.chat_recovery.fence import RunFence, open_run_session
from app.config import settings
from app.models.execution_contract import Participant
from app.models.team import Split, SplitAttempt, Task
from app.services.execution_contract.identity import digest
from app.team.access import deny, lock_team, owner, pair, resolve, screen, stored_pins
from app.team.contract import new_reference
from app.team.lease import current_lease
from app.team.messages import TeamSession
from app.team.split_proof import issue, latest, renew, seal, start_digest, token_proof

TEMP = "temporary-researcher"
START = "start_team_task"
WAIT = "wait_team_task"
TEAM_TASKS = (
    "## Team tasks\n"
    "Start a collaborative assignment with start_team_task. "
    "You are the parent and can answer your own subagents. "
    "Copy subagent_type exactly from the registered task catalog, including any "
    "agent_ prefix. A role label or a teammate ID is not a subagent_type. "
    "Use only the requested roles. Never delegate your own role. "
    "Use temporary-researcher only for a requested role without a registered agent. "
    "Keep each task description to a short statement of the actual assignment. "
    "Keep tool parameters out of it. Never invent missing evidence or ask a "
    "subagent to fabricate it. Report any remaining gaps. "
    "By default omit await_question. A single assignee should ask you directly. "
    "Only when two different subagents must consult each other, "
    "start their data source with await_question=true then immediately start "
    "the asker with await_question=false. The asker should find its peer by public "
    "scope and ask a required question directly. Do not relay peer data. "
    "Wait by task_id, one tool call at a time. "
    "For an incoming team question use reply_team_message if you know the answer. "
    "If the user must decide, use request_user_decision, never ask_user for it. "
    "Answer any question and wait again before finishing."
)


@dataclass
class Launch:
    fence: RunFence
    lease: PreparedRunLease
    team_id: UUID
    key: UUID
    delegation: UUID
    path: str
    namespace: str
    dynamic: bool
    tool_call_id: str
    question: UUID | None = None
    continuing: bool = False
    notify: asyncio.Event = field(default_factory=asyncio.Event)
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    reply: asyncio.Event = field(default_factory=asyncio.Event)
    worker: asyncio.Task[None] | None = None
    listen: bool = False


@dataclass
class Dispatch:
    children: dict[str, Any]
    controls: dict[str, Any]
    namespace: str
    call_id: str
    args: dict
    launch: Launch | None = None


dispatch: ContextVar[Dispatch | None] = ContextVar("team_split_dispatch", default=None)
child_scope: ContextVar[Launch | None] = ContextVar("team_split_child", default=None)


def current() -> PreparedRunLease:
    lease = current_lease.get()
    if not lease or not settings.team_split_enabled or not settings.team_messaging_enabled:
        raise deny()
    get_prepared_run_registry().acquire(lease.binding, token=lease.token, digest=lease.digest)
    return lease


async def begin(
    db: AsyncSession,
    s: TeamSession,
    call_id: str,
    subagent_type: str,
    description: str,
    await_question: bool = False,
) -> dict:
    from app.authz.execution_access import Pins, check_access
    from app.services.independent_job_runs import reached_open_task_limit
    from app.team.parking import price
    from app.team.settings import read_policy

    context = dispatch.get()
    lease = current()
    fence = s.fence
    if not context or not description.strip() or len(description) > 4000 or not context.namespace:
        raise deny()
    child = context.children.get(subagent_type)
    if not child or child.origin != "declarative" or "send_team_message" not in child.tools:
        raise deny()
    control = context.controls.get(child.child_id)
    dynamic = child.name == TEMP and control is None
    if not control and not dynamic:
        raise deny()
    team, root = await s.begin(db)
    from app.team.sources import authorized

    if not await authorized(db, fence.tenant, team.conversation_id, private=False, inputs=True):
        raise deny()
    if root.task.mode != "root" or not root.policy.team_parent or not root.task.team_parent:
        raise deny()
    if await reached_open_task_limit(db, team.conversation_id, fence.tenant) is not None:
        raise deny()
    aid = control.child_agent_id if control else None
    if aid:
        actor = await db.scalar(
            select(Participant).filter_by(
                run_id=fence.run_id, actor_agent_id=aid, parent_path_id=root.participant.path_id
            )
        )
        if (
            not actor
            or not (
                await check_access(
                    db,
                    actor.participant_id,
                    "child",
                    Pins(fence.tenant, fence.pins_for(aid)),
                    ask_lenders=False,
                )
            ).allowed
        ):
            raise deny()
        if not (await read_policy(db, fence.tenant, aid)).effective.team_parent:
            raise deny()
    quote = await price(db, team, root.run, delegated_agent=aid)
    if (await screen(db, root, root, description))[0] != description:
        raise deny()
    ident = new_reference()
    delegation = uuid5(uuid5(aid, context.namespace), call_id) if aid else ident
    row = Split(
        **owner(fence.tenant),
        team_id=team.id,
        id=ident,
        run_id=fence.run_id,
        call_id=call_id,
        namespace=context.namespace,
        path=child.child_id,
        child_agent_id=aid,
        delegation_id=delegation,
        runtime_digest=digest([child.token, lease.digest, quote.rate_version]),
        arguments_digest=start_digest(subagent_type, description, await_question),
        state="queued",
    )
    db.add(row)
    if dynamic:
        from sqlalchemy import func

        number = await db.scalar(select(func.max(Task.number)).filter_by(team_id=team.id))
        source = root.task
        db.add(
            Task(
                **owner(fence.tenant),
                team_id=team.id,
                id=ident,
                participant_id=root.participant.participant_id,
                delegation_id=ident,
                conversation_id=team.conversation_id,
                branch=team.branch,
                checkpoint=context.namespace,
                mode="dynamic",
                number=(number or 0) + 1,
                label="임시 리서처",
                runtime_digest=source.runtime_digest,
                credential_refs=source.credential_refs,
                team_parent=source.team_parent,
                team_peer=source.team_peer,
                policy=source.policy,
                state="running",
                deadline=team.closes_at,
            )
        )
    await db.flush()
    db.add(issue(row, fence, lease))
    await db.flush()
    context.launch = Launch(
        fence,
        lease,
        team.id,
        ident,
        delegation,
        child.child_id,
        context.namespace,
        dynamic,
        call_id,
    )
    return {"task_id": str(ident), "status": "accepted"}


async def locked(
    db: AsyncSession, fence: RunFence, team_id: UUID, key: UUID, lease: PreparedRunLease
):
    ctx = fence.tenant
    if (
        not settings.team_split_enabled
        or not settings.team_messaging_enabled
        or lease.binding.run_id != fence.run_id
    ):
        raise deny()
    get_prepared_run_registry().acquire(lease.binding, token=lease.token, digest=lease.digest)
    team = await lock_team(db, ctx, team_id, fence)
    row = await db.scalar(
        select(Split)
        .filter_by(**owner(ctx), id=key, team_id=team.id, run_id=fence.run_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        not row
        or team.closed
        or row.path not in lease.binding.participant_paths
        or (
            lease.binding.tenant_id,
            lease.binding.org_id,
            lease.binding.user_id,
            lease.binding.conversation_id,
        )
        != (ctx.tenant_id, ctx.org_id, ctx.user_id, team.conversation_id)
    ):
        raise deny()
    attempt = await latest(db, row, lease.digest)
    root_id = await db.scalar(select(Task.id).filter_by(team_id=team.id, mode="root"))
    if not root_id:
        raise deny()
    root = await resolve(db, team, root_id, await stored_pins(db, ctx, team, root_id), "send")
    if root.run.id != fence.run_id or not root.task.team_parent or not root.policy.team_parent:
        raise deny()
    if (
        not root.run.runtime_materialized_at
        or root.run.runtime_materialization_sha256 != lease.digest
    ):
        raise deny()
    if attempt.generation != fence.generation:
        attempt = await renew(db, team, root, row, attempt, fence, lease)
    if attempt.lease_digest != token_proof(lease):
        raise deny()
    return team, root, row, attempt


async def authorize(item: Launch, child: Any, description: str) -> bool:
    from app.async_tasks.slots import split_slot_available
    from app.team.parking import price

    async with open_run_session(item.fence) as db:
        team, root, row, attempt = await locked(db, item.fence, item.team_id, item.key, item.lease)
        quote = await price(db, team, root.run, delegated_agent=row.child_agent_id)
        if (
            row.state != "queued"
            or attempt.state != "ready"
            or row.arguments_digest != start_digest(child.name, description, item.listen)
            or row.runtime_digest != digest([child.token, item.lease.digest, quote.rate_version])
            or row.namespace != item.namespace
            or row.delegation_id != item.delegation
            or row.path != item.path
        ):
            raise deny()
        from app.team.split_wait import blocked

        if await blocked(db, root) or not await split_slot_available(
            db, item.fence.tenant, team.conversation_id
        ):
            return False
        row.state = "running"
        attempt.state = "executing"
        attempt.authority_digest = seal(row, attempt, item.lease.digest)
        await db.commit()
        return True


async def checked_result(db, team, root, row, text):
    from app.team.context import check_context

    ctx = root.pins.context
    tid = await db.scalar(
        select(Task.id).filter_by(team_id=team.id, delegation_id=row.delegation_id)
    )
    if not tid or not text:
        raise deny()
    source = await resolve(
        db, team, tid, await stored_pins(db, ctx, team, tid), "read", accepted=True
    )
    pair(source, root)
    await check_context(db, ctx, team, sender=tid)
    safe, _, _ = await screen(db, source, root, text)
    if not safe or safe != text:
        raise deny()


async def child_checkpoint(item: Launch, text: str) -> str:

    lease = get_prepared_run_registry().acquire(
        item.lease.binding, token=item.lease.token, digest=item.lease.digest
    )
    return await verify_child_checkpoint(lease.checkpointer, item, text)


async def verify_child_checkpoint(saver, item: Launch, text: str) -> str:
    from langchain_core.messages import AIMessage

    from app.agent_runtime.checkpoint_messages import checkpoint_messages
    from app.agent_runtime.delegated_child_checkpoint import checked_child_id
    from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY

    fence = item.fence
    saved = await saver.aget_tuple(
        {
            "configurable": {
                "thread_id": str(fence.conversation_id),
                "checkpoint_ns": item.namespace,
                CHECKPOINT_TENANT_KEY: str(fence.tenant.tenant_id),
                "moldy_run_id": str(fence.run_id),
            }
        }
    )
    if not saved or not (
        cp := checked_child_id(
            saved,
            fence.conversation_id,
            fence.run_id,
            fence.tenant.tenant_id,
            item.namespace,
            item.tool_call_id,
        )
    ):
        raise deny()
    messages = await checkpoint_messages(saver, saved)
    if (
        not messages
        or not isinstance(last := messages[-1], AIMessage)
        or last.tool_calls
        or last.text.rstrip() != text
    ):
        raise deny()
    return cp


async def finish(item: Launch, text: str | None) -> None:
    cp = await child_checkpoint(item, text) if text else None
    async with open_run_session(item.fence) as db:
        team, root, row, attempt = await locked(db, item.fence, item.team_id, item.key, item.lease)
        if text:
            if row.state != "running" or attempt.state != "executing":
                raise deny()
            await checked_result(db, team, root, row, text)
            attempt.checkpoint = cp
            row.result = text
            row.result_digest = digest([str(row.id), cp, text])
            row.state = "done"
            attempt.state = "finished"
            attempt.authority_digest = seal(row, attempt, item.lease.digest)
        elif row.state in ("waiting", "queued", "running"):
            row.state = attempt.state = "review"
        else:
            raise deny()
        from app.async_tasks.slots import release

        await db.flush()
        await release(db, item.fence.tenant, team.conversation_id)
        await db.commit()


async def collect(db: AsyncSession, s: TeamSession, call_id: str, task_id: UUID) -> dict:
    team, root, row, attempt = await locked(db, s.fence, s.team_id, task_id, current())
    from app.team.split_wait import blocked

    if s.task_id != root.task.id or await blocked(db, root):
        raise deny()
    result = {"task_id": str(row.id), "status": row.state}
    if row.state in ("queued", "running"):
        from app.models.team import Message

        pending = await db.scalar(
            select(Message)
            .filter_by(
                team_id=team.id,
                recipient_id=s.task_id,
                kind="question",
                decision="open",
                required=True,
            )
            .order_by(Message.sequence)
            .limit(1)
        )
        if not pending:
            raise deny()
        from app.team.delivery import checked_body

        await checked_body(db, pending, await s.bind(db, team, pending.sender_id, "read"), root)
        result.update(status="question_pending", question_id=str(pending.id))
    if row.state == "waiting":
        from app.team.split_wait import waiting_id

        result.update(
            status="waiting_for_reply", question_id=await waiting_id(db, team.id, row.delegation_id)
        )
    if row.state == "cancelled":
        result.update(
            status="stopped",
            instruction=(
                "The user stopped this task. Do not start it again. "
                "Tell the user it was stopped and has no result."
            ),
        )
    if row.state == "returned":
        result["status"] = "already_returned"
    if row.state == "done":
        if (
            not row.result
            or not attempt.checkpoint
            or attempt.state != "finished"
            or row.result_digest != digest([str(row.id), attempt.checkpoint, row.result])
        ):
            raise deny()
        await checked_result(db, team, root, row, row.result)
        from app.models.conversation import Conversation
        from app.team.access import clock

        conv = await db.get_one(Conversation, team.conversation_id)
        conv.memory_external_content_at = conv.memory_external_content_at or await clock(db)
        row.state = "returned"
        row.collected_by = call_id
        attempt.authority_digest = seal(row, attempt, current().digest)
        result.update(status="completed", result=row.result)
    return result


async def retry_slot(item: Launch) -> None:
    try:
        await asyncio.wait_for(item.reply.wait(), 0.2)
        item.reply.clear()
    except TimeoutError:
        pass


async def start_child(item: Launch, request: Any, execute: Any, child: Any) -> None:
    from langchain_core.messages import ToolMessage
    from langgraph.types import Command

    token = child_scope.set(item)
    try:
        args = request.tool_call["args"]
        if item.continuing and not item.listen:
            from app.team.split_wait import resume

            if not item.question:
                raise deny()
            await resume(item)
        else:
            item.listen = args.get("await_question", False)
            async with asyncio.timeout(300):
                while not await authorize(item, child, args["description"]):
                    await retry_slot(item)
        child_args = {k: v for k, v in args.items() if k != "await_question"}
        response = await execute(
            request.override(tool_call={**request.tool_call, "name": "task", "args": child_args})
        )
        messages = (
            response.update.get("messages", [])
            if isinstance(response, Command) and isinstance(response.update, dict)
            else [response]
        )
        values = [
            m.content
            for m in messages
            if isinstance(m, ToolMessage)
            and m.tool_call_id == request.tool_call["id"]
            and m.status == "success"
            and isinstance(m.content, str)
        ]
        await finish(item, values[0] if len(values) == 1 else None)
    except Exception as exc:
        import logging

        logging.getLogger(__name__).warning("Team child stopped (%s)", type(exc).__name__)
        try:
            await finish(item, None)
        except Exception:
            logging.getLogger(__name__).warning("Team child could not confirm its result")
    finally:
        item.notify.clear()
        child_scope.reset(token)
        item.ready.set()


async def route(request, handler, children, controls, workers, execute):
    name = request.tool_call["name"]
    config = request.runtime.config["configurable"]
    context = Dispatch(
        children,
        controls,
        config.get("checkpoint_ns", ""),
        request.tool_call["id"],
        request.tool_call["args"],
    )
    if name in ("reply_team_message", "request_user_decision"):
        import json

        from langchain_core.messages import ToolMessage

        response = await handler(request)
        if (
            not isinstance(response, ToolMessage)
            or not isinstance(response.content, str)
            or "error" in json.loads(response.content)
        ):
            return response
        for pending in workers.values():
            if pending.question and str(pending.question) == str(
                request.tool_call["args"].get("question_id")
            ):
                pending.notify.clear()
                pending.ready.clear()
                pending.reply.set()
        return response
    if name == WAIT:
        from app.team.split_restart import restore_workers

        await restore_workers(request, context, workers, execute)
        try:
            key = UUID(str(request.tool_call["args"]["task_id"]))
        except (ValueError, KeyError, TypeError):
            return await handler(request)
        entry = workers.get(key)
        if entry:
            from app.team.split_checkpoint import remember
            from app.team.split_wait import wait_for_progress

            await remember(entry, context.call_id)
            await wait_for_progress(entry, workers)
    token = dispatch.set(context)
    try:
        response = await handler(request)
    finally:
        dispatch.reset(token)
    if name == START and (item := context.launch):
        workers[item.key] = item
        child = context.children[request.tool_call["args"]["subagent_type"]]
        item.worker = asyncio.create_task(start_child(item, request, execute, child))
    return response


async def dynamic_session(db: AsyncSession, fence: RunFence, item: Launch) -> TeamSession:
    if current().token != item.lease.token or item.fence != fence:
        raise deny()
    team, root, row, attempt = await locked(db, fence, item.team_id, item.key, item.lease)
    if (
        row.state != "running"
        or attempt.state != "executing"
        or row.child_agent_id
        or item.delegation != row.id
    ):
        raise deny()
    pins = {
        tid: await stored_pins(db, fence.tenant, team, tid)
        for tid in await db.scalars(select(Task.id).filter_by(team_id=team.id))
    }
    return TeamSession(team.id, row.id, fence, pins)


async def check_dynamic_boundary(db: AsyncSession, fence: RunFence, path: str) -> None:
    from app.chat_recovery.fence import ExecutionPermissionChanged
    from app.services.execution_contract.identity import ContractError
    from app.team.settings import read_policy

    item = child_scope.get()
    if (
        not item
        or not item.dynamic
        or item.path != path
        or path != f"root/{TEMP}"
        or fence != item.fence
    ):
        raise ExecutionPermissionChanged("Unbound prepared participant")
    row = await db.scalar(
        select(Split).filter_by(
            **owner(fence.tenant),
            id=item.key,
            team_id=item.team_id,
            run_id=fence.run_id,
            path=path,
            child_agent_id=None,
            state="running",
        )
    )
    attempt = await db.scalar(
        select(SplitAttempt).filter_by(
            **owner(fence.tenant),
            invocation_id=item.key,
            generation=fence.generation,
            state="executing",
        )
    )
    if (
        not row
        or not attempt
        or row.delegation_id != item.delegation
        or attempt.lease_digest != token_proof(item.lease)
        or attempt.authority_digest != seal(row, attempt, item.lease.digest)
        or not settings.team_split_enabled
        or not settings.team_messaging_enabled
    ):
        raise ExecutionPermissionChanged("Team assignment unavailable")
    get_prepared_run_registry().acquire(
        item.lease.binding, token=item.lease.token, digest=item.lease.digest
    )
    try:
        task = await db.get_one(Task, item.key)
        person = await db.get_one(Participant, task.participant_id)
        if (
            not person.actor_agent_id
            or not task.team_parent
            or not (
                await read_policy(db, fence.tenant, person.actor_agent_id)
            ).effective.team_parent
        ):
            raise deny()
    except ContractError as exc:
        raise ExecutionPermissionChanged("Team assignment unavailable") from exc
