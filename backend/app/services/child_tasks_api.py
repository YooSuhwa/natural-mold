"""Private projections and serialized user commands for in-conversation child tasks."""

import asyncio
from collections.abc import AsyncIterator
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.authz.child_task_authorization import authorize_child_target
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.conversation_scope import require_private_conversation
from app.authz.execution_transaction_tracker import claimed_locks
from app.authz.org_context import OrgContext
from app.authz.run_decisions import open_request_memo
from app.child_tasks.errors import ChildTaskStopped
from app.child_tasks.persistence import settle_child_status_locked
from app.conversation_gate.policy import current_web_ingress_policy
from app.conversation_gate.stream_text import checked_message_text
from app.exceptions import AppError, ConflictError, NotFoundError
from app.feature_settings import child_instructions_allowed
from app.models.agent_lifecycle import ConversationRunAgent
from app.models.conversation import INDEPENDENT_JOB_SOURCE, Conversation
from app.models.conversation_child_task import ConversationChildInstruction, ConversationChildTask
from app.models.conversation_run import ConversationRun
from app.schemas.conversation_child_task import (
    ChildInstructionCreate,
    ChildTaskPage,
    ChildTaskResponse,
)
from app.services.conversation_run_service import readable_conversation_run_ids
from app.services.returned_turns import TeamCheck, has_team, shown_turns

_CONVERSATIONAL = {"running", "awaiting_approval"}


def _not_found() -> NotFoundError:
    return NotFoundError("CHILD_TASK_NOT_FOUND", "위임한 작업을 찾을 수 없습니다.")


async def _authorize_target(
    db: AsyncSession,
    context: OrgContext,
    child: ConversationChildTask,
) -> ConversationRun:
    try:
        return await authorize_child_target(
            db, context, child.current_run_id, child.child_agent_id, require_active=False
        )
    except ChildTaskStopped as exc:
        if exc.reason == "revoked":
            raise _not_found() from None
        raise ConflictError("CHILD_TASK_STOPPED", "위임한 작업이 종료되었습니다.") from None
    except AppError as exc:
        if exc.status in {403, 404}:
            raise _not_found() from None
        raise


async def _view(db: AsyncSession, child: ConversationChildTask) -> ChildTaskResponse:
    await db.refresh(child, ["instructions"])
    return ChildTaskResponse.model_validate(child)


async def _in_conversation(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> Select[tuple[ConversationChildTask]]:
    current = aliased(ConversationRun)
    stmt = (
        select(ConversationChildTask)
        .join(ConversationRun, ConversationRun.id == ConversationChildTask.run_id)
        .join(current, current.id == ConversationChildTask.current_run_id)
        .where(
            ConversationRun.conversation_id == conversation.id,
            current.conversation_id == ConversationRun.conversation_id,
            private_run_predicate(context),
        )
        .execution_options(populate_existing=True)
    )
    readable = await readable_conversation_run_ids(db, conversation, context)
    if readable is not None:
        stmt = stmt.where(
            ConversationChildTask.run_id.in_(readable),
            ConversationChildTask.current_run_id.in_(readable),
        )
    return stmt


async def readable_child_links(
    db: AsyncSession,
    conversation: Conversation,
    context: OrgContext,
    run_id: UUID,
    agent_id: UUID,
    delegation_id: UUID,
) -> UUID | None:
    """Match a currently authorized participant to one readable invocation."""
    from uuid import uuid5

    scoped = await _in_conversation(db, conversation, context)
    children = await db.scalars(
        scoped.where(
            ConversationChildTask.current_run_id == run_id,
            ConversationChildTask.child_agent_id == agent_id,
        )
    )
    matches = [
        child
        for child in children
        if uuid5(uuid5(agent_id, child.checkpoint_ns), child.tool_call_id) == delegation_id
    ]
    if len(matches) != 1:
        return None
    child = matches[0]
    if child.run_id != run_id:
        from app.authz.child_task_authorization import (
            child_history_target,
            child_history_target_is_current,
        )
        from app.models.organization import Organization

        epoch = await db.scalar(select(Organization.authz_epoch).filter_by(id=context.org_id))
        if epoch is None:
            return None
        target = await child_history_target(
            db, context, run_id, agent_id, conversation_id=conversation.id, epoch=epoch
        )
        if not target or not await child_history_target_is_current(
            db, context, target, (child.run_id, run_id)
        ):
            return None
    return child.id


async def allow_legacy_child_details(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> bool:
    if conversation.source == INDEPENDENT_JOB_SOURCE or await child_instructions_allowed(
        db, context
    ):
        return False
    accepted_root = (
        select(ConversationRunAgent.id)
        .join(ConversationRun, ConversationRun.id == ConversationRunAgent.run_id)
        .where(
            ConversationRun.conversation_id == conversation.id,
            ConversationRun.run_source == "CHAT",
            private_run_predicate(context),
            ConversationRunAgent.role == "root",
            ConversationRunAgent.identity_mode_at_accept.is_not(None),
        )
    )
    return not await db.scalar(select(accepted_root.exists()))


async def _candidate_ids(
    db: AsyncSession, scoped: Select[tuple[ConversationChildTask]], batch_size: int
) -> AsyncIterator[UUID]:
    ordered = scoped.with_only_columns(ConversationChildTask.id).order_by(
        ConversationChildTask.status.in_(_CONVERSATIONAL).desc(),
        ConversationChildTask.created_at.desc(),
        ConversationChildTask.id,
    )
    raw_offset = 0
    while True:
        ids = (await db.scalars(ordered.offset(raw_offset).limit(batch_size))).all()
        await db.rollback()
        for child_id in ids:
            yield child_id
        if len(ids) < batch_size:
            return
        raw_offset += len(ids)


async def list_child_tasks(
    db: AsyncSession,
    conversation_id: UUID,
    context: OrgContext,
    *,
    limit: int = 50,
    offset: int = 0,
) -> ChildTaskPage:
    conversation = await require_private_conversation(db, conversation_id, context)
    enabled = await child_instructions_allowed(db, context)
    allow_legacy = await allow_legacy_child_details(db, conversation, context)
    scoped = await _in_conversation(db, conversation, context)
    result: list[ChildTaskResponse] = []
    visible_count = 0
    next_offset = None
    screen = TeamCheck()
    async for child_id in _candidate_ids(db, scoped, max(50, limit + 1)):
        open_request_memo()
        try:
            child, _ = await _load(db, conversation_id, child_id, context, screen=screen)
            if len(result) == limit:
                next_offset = offset + limit
                break
            if visible_count >= offset:
                result.append(await _view(db, child))
            visible_count += 1
        except NotFoundError:
            pass
        finally:
            await db.rollback()
    return ChildTaskPage(
        items=result,
        next_offset=next_offset,
        enabled=enabled,
        allow_legacy_details=allow_legacy,
    )


async def _load(
    db: AsyncSession,
    conversation_id: UUID,
    child_id: UUID,
    context: OrgContext,
    *,
    command: bool = False,
    screen: TeamCheck | None = None,
) -> tuple[ConversationChildTask, ConversationRun]:
    """``screen``: only what the screen shows of the chat (``returned_turns.shown_turns``). That is
    checked in a transaction of its own, because it locks more than one child."""
    conversation = await require_private_conversation(db, conversation_id, context)
    scoped = await _in_conversation(db, conversation, context)
    stmt = scoped.where(ConversationChildTask.id == child_id)
    row = (await db.execute(stmt.add_columns(has_team(conversation_id)))).one_or_none()
    if row is None:
        raise _not_found()
    child, in_team = row
    if screen and in_team:
        denied = (await shown_turns(db, context, conversation_id, screen)).denied
        hidden = denied & {child.run_id, child.current_run_id}
        await db.rollback()
        if hidden:
            raise _not_found()
        return await _load(db, conversation_id, child_id, context, command=command)
    current_id = child.current_run_id
    run = await _authorize_target(db, context, child)
    if command and conversation.source == INDEPENDENT_JOB_SOURCE:
        raise ConflictError(
            "CHILD_TASK_CLOSED", "현재 상태에서는 위임한 작업을 변경할 수 없습니다."
        )
    with claimed_locks(db):
        child = await db.scalar(stmt.with_for_update(of=ConversationChildTask))
    if child is None:
        raise _not_found()
    if child.current_run_id != current_id:
        raise ConflictError("CHILD_TASK_MOVED", "실행이 재개되었습니다. 다시 시도해 주세요.")
    return child, run


async def _require_open(
    db: AsyncSession,
    context: OrgContext,
    child: ConversationChildTask,
    run: ConversationRun,
) -> None:
    parent_open = run.is_active and run.status == "running"
    if run.status == "interrupted" and child.status == "awaiting_approval":
        successor = await db.scalar(
            select(ConversationRun.id)
            .where(
                ConversationRun.conversation_id == run.conversation_id,
                ConversationRun.parent_run_id == run.id,
                ConversationRun.source == "resume",
                private_run_predicate(context),
            )
            .limit(1)
        )
        parent_open = successor is None
    if not parent_open or run.cancel_requested_at or child.status not in _CONVERSATIONAL:
        raise ConflictError(
            "CHILD_TASK_CLOSED", "현재 상태에서는 위임한 작업을 변경할 수 없습니다."
        )


async def instruct_child(
    db: AsyncSession,
    conversation_id: UUID,
    child_id: UUID,
    context: OrgContext,
    payload: ChildInstructionCreate,
) -> ChildTaskResponse:
    child, _ = await admit_child_instruction(db, conversation_id, child_id, context, payload)
    response = await _view(db, child)
    await db.commit()
    return response


async def _checked_instruction(
    db: AsyncSession, conversation_id: UUID, context: OrgContext, text: str
) -> str:
    """What a protected chat may keep of an instruction. A blocking company refuses it here."""
    conversation = await require_private_conversation(db, conversation_id, context)
    if conversation.source not in ("ui", "draft"):
        return text
    policy = await current_web_ingress_policy(db, context.tenant_id)
    if policy.mode != "enforce":
        return text
    return await checked_message_text(policy, text, direction="ingress")


async def admit_child_instruction(
    db: AsyncSession,
    conversation_id: UUID,
    child_id: UUID,
    context: OrgContext,
    payload: ChildInstructionCreate,
) -> tuple[ConversationChildTask, ConversationChildInstruction]:
    text = await _checked_instruction(db, conversation_id, context, payload.text)
    child, run = await _load(db, conversation_id, child_id, context, command=True)
    request = await db.scalar(
        select(ConversationChildInstruction).where(
            ConversationChildInstruction.child_id == child.id,
            ConversationChildInstruction.client_request_id == payload.client_request_id,
        )
    )
    if request:
        if request.text not in (text, payload.text):
            raise ConflictError(
                "CHILD_INSTRUCTION_CONFLICT", "같은 요청 ID에 다른 지시가 있습니다."
            )
    else:
        if not await child_instructions_allowed(db, context):
            raise ConflictError("CHILD_TASKS_DISABLED", "현재 새 지시를 접수할 수 없습니다.")
        await _require_open(db, context, child, run)
        from app.services.moldy_access_run import require_main_action
        from app.services.moldy_context import is_main_execution

        if await is_main_execution(db, context, conversation_id):
            await require_main_action(db, context, "update", run=run)
        last = await db.scalar(
            select(func.max(ConversationChildInstruction.sequence)).where(
                ConversationChildInstruction.child_id == child.id
            )
        )
        request = ConversationChildInstruction(
            child_id=child.id,
            client_request_id=payload.client_request_id,
            sequence=(last or 0) + 1,
            text=text,
            status="pending",
        )
        db.add(request)
        await db.flush()
    return child, request


async def lock_child_for_cancel(
    db: AsyncSession,
    conversation_id: UUID,
    child_id: UUID,
    context: OrgContext,
    *,
    screen: TeamCheck | None = None,
) -> ConversationChildTask:
    child, run = await _load(db, conversation_id, child_id, context, command=True, screen=screen)
    if child.status != "cancelled":
        await _require_open(db, context, child, run)
    return child


async def cancel_child(
    db: AsyncSession,
    conversation_id: UUID,
    child_id: UUID,
    context: OrgContext,
) -> ChildTaskResponse:
    child = await lock_child_for_cancel(db, conversation_id, child_id, context, screen=TeamCheck())
    if child.status != "cancelled":
        from app.team.cancellation import close_child_exchange

        await close_child_exchange(db, context, conversation_id, child)
        await settle_child_status_locked(db, child, status="cancelled")
        await db.flush()
        await db.refresh(child)
    response = await _view(db, child)
    await db.commit()
    return response


async def wait_for_child(
    db: AsyncSession,
    conversation_id: UUID,
    child_id: UUID,
    context: OrgContext,
    timeout_seconds: float,
) -> ChildTaskResponse:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    screen = TeamCheck()
    while True:
        open_request_memo()
        child, _ = await _load(db, conversation_id, child_id, context, screen=screen)
        response = await _view(db, child)
        await db.rollback()
        remaining = deadline - loop.time()
        if response.status != "running" or remaining <= 0:
            return response
        await asyncio.sleep(min(0.5, remaining))
