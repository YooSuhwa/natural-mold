"""Plan 8.8 checkpointer gate: block before the pool, not compare after the read (I-06).

The LangGraph checkpointer runs on its own psycopg pool outside Moldy RLS, so
company isolation for checkpoints is this gate plus the metadata cross-check
(``app.tenancy.checkpoint_audit``). ``conversation_checkpointer`` reads the
conversation row through the caller's (company-scoped) session and returns the
saver only when the conversation's company, organization and owner match the
context; any mismatch is the same 404 as a missing conversation.

``loaded_conversation_checkpointer`` is the same gate for callers that already
hold the row; ``thread_checkpointers`` covers builder and assistant threads.
Call sites that still use ``get_checkpointer()`` directly are pinned, with the
reason each one needs no gate, by ``tests/authz/test_i06_conversation_checkpointer.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from itertools import dropwhile
from typing import Any, cast

from langchain_core.messages import AIMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.own_history import own_thread
from app.database import TenantScoped
from app.error_codes import conversation_not_found
from app.models.conversation import Conversation
from app.schemas.conversation_graph_input import agent_inbox_metadata


def _thread_uuid(thread_id: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(thread_id)
    except ValueError:
        return None


def require_row_scope(scope: tuple[object, object, object] | None, ctx: TenantScoped) -> None:
    """404 unless a conversation's ``(tenant_id, org_id, user_id)`` matches ``ctx``."""
    org_id = getattr(ctx, "org_id", None)
    if scope is None:
        raise conversation_not_found()
    tenant_id, row_org_id, user_id = scope
    if (
        tenant_id != ctx.tenant_id
        or (org_id is not None and row_org_id != org_id)
        or (ctx.user_id is not None and user_id != ctx.user_id)
    ):
        raise conversation_not_found()


async def _owned_thread(db: AsyncSession, thread_id: str, ctx: TenantScoped):
    """404 unless ``thread_id`` is a conversation of ``ctx``'s company (and org/owner)."""
    conversation_id = _thread_uuid(thread_id)
    row = None
    if conversation_id is not None:
        row = (
            await db.execute(
                select(Conversation.tenant_id, Conversation.org_id, Conversation.user_id)
                .where(Conversation.id == conversation_id)
                .execution_options(autoflush=False)
            )
        ).one_or_none()
    require_row_scope(None if row is None else tuple(row), ctx)
    return row


async def team_wait_position(
    db: AsyncSession,
    ctx: TenantScoped,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    question_id: uuid.UUID,
) -> tuple[str, str]:
    """Check a wait marker while holding terminal locks. Never expose messages or the saver."""
    from app.agent_runtime.checkpoint_messages import run_checkpoint
    from app.team.access import deny
    from app.team.continuation import only_interrupt

    await _owned_thread(db, str(conversation_id), ctx)
    saver = default_saver()
    saved = await run_checkpoint(conversation_id, run_id, saver=saver, tenant_id=ctx.tenant_id)
    head = await saver.aget_tuple(
        {"configurable": {"thread_id": str(conversation_id), "checkpoint_ns": ""}}
    )
    if not saved or not head or head.checkpoint["id"] != saved.checkpoint["id"]:
        raise deny()
    _, item = only_interrupt(saved, question_id)
    return saved.checkpoint["id"], item.id


async def run_answers(
    db: AsyncSession,
    ctx: TenantScoped,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    child: tuple[str, str] | None,
) -> tuple[str, set[str | None]] | None:
    """``saved_answers`` of a run that ends, asked while holding terminal locks. Never expose
    messages or the saver."""
    from app.agent_runtime.delegated_child_checkpoint import saved_answers

    await _owned_thread(db, str(conversation_id), ctx)
    return await saved_answers(default_saver(), conversation_id, run_id, ctx.tenant_id, child)


async def run_first_answer(
    db: AsyncSession, ctx: TenantScoped, conversation_id: uuid.UUID, run_id: uuid.UUID
) -> str | None:
    """The first answer after the person's question that a run went on from. Never expose
    messages or the saver."""
    from app.agent_runtime.checkpoint_messages import checkpoint_messages, run_checkpoint
    from app.agent_runtime.runtime.placed_context import latest_question

    await _owned_thread(db, str(conversation_id), ctx)
    saver = default_saver()
    saved = await run_checkpoint(conversation_id, run_id, saver=saver, tenant_id=ctx.tenant_id)
    messages = list(await checkpoint_messages(saver, saved)) if saved else []
    asked = [message for message in messages if not agent_inbox_metadata(message.response_metadata)]
    question = latest_question(asked)
    after = dropwhile(lambda message: message.id != question, messages)
    return next((message.id for message in after if isinstance(message, AIMessage)), None)


async def run_branch_head(
    db: AsyncSession,
    ctx: TenantScoped,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    fork_point: str,
) -> str | None:
    """Where a run ended the branch it began at ``fork_point``, asked while holding terminal locks.

    Never expose messages or the saver: who may read the thread is decided when it is read.
    """
    from app.agent_runtime.checkpoint_messages import selected_head
    from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY

    await _owned_thread(db, str(conversation_id), ctx)
    head = await selected_head(default_saver(), str(conversation_id), ctx.tenant_id, fork_point)
    if (
        head is None
        or head.metadata.get("moldy_run_id") != str(run_id)
        or head.metadata.get(CHECKPOINT_TENANT_KEY) != str(ctx.tenant_id)
        or head.checkpoint["id"] == fork_point
    ):
        return None
    return head.checkpoint["id"]


async def require_conversation_thread(
    db: AsyncSession,
    thread_id: str,
    ctx: TenantScoped,
    *,
    goes_on: bool = False,
    without: frozenset[uuid.UUID] | None = None,
) -> None:
    """``goes_on``: the chat is taken further, or its places are compared, and none of it is shown
    or told here. What its agent may still be told is settled when the run starts
    (``app.team.withdrawn``).

    ``without``: what the run that is read left out or the screen does not show, so nothing of
    it rests on that."""
    row = await _owned_thread(db, thread_id, ctx)
    conversation_id = _thread_uuid(thread_id)
    if row is not None and row.org_id and row.user_id and conversation_id:
        from app.authz.org_context import OrgContext
        from app.team.context import can_read_thread
        from app.team.sources import authorized

        owner = OrgContext(org_id=row.org_id, tenant_id=row.tenant_id, user_id=row.user_id)
        readable = (
            await authorized(db, owner, conversation_id, private=True, inputs=False)
            if goes_on
            else await can_read_thread(db, owner, conversation_id, without=without)
        )
        if not readable:
            raise conversation_not_found()


def default_saver() -> Any:
    """``checkpointer.get_checkpointer`` looked up at call time (its tests' patch surface)."""
    from app.agent_runtime import checkpointer

    return checkpointer.get_checkpointer()


def deferred_saver() -> Callable[[], Any]:
    """``default_saver`` itself, for callers that open the pool later (inside their own try)."""
    return default_saver


async def conversation_checkpointer[S](
    thread_id: str,
    ctx: TenantScoped,
    *,
    db: AsyncSession,
    saver: Callable[[], S] = default_saver,
    goes_on: bool = False,
    without: frozenset[uuid.UUID] | None = None,
) -> S:
    """The checkpointer for one conversation thread, after the company gate.

    Callers that bind ``get_checkpointer`` at module level pass that binding (the
    patch surface their tests use); it is only called once the gate passed. Inside
    ``own_history`` a prepared run gets a reader of its own thread in place of the default saver.
    """
    await require_conversation_thread(db, thread_id, ctx, goes_on=goes_on, without=without)
    history = await own_thread(db, thread_id, ctx)
    if history is not None and saver is default_saver:
        return cast(S, history)
    if history is not None and saver is deferred_saver:
        return cast(S, lambda: history)
    return saver()


async def loaded_conversation_checkpointer[S](
    conversation: Conversation,
    ctx: TenantScoped,
    *,
    db: AsyncSession | None,
    saver: Callable[[], S] = default_saver,
    goes_on: bool = False,
    without: frozenset[uuid.UUID] | None = None,
) -> S:
    """The same gate for callers holding the row; without a session the row is checked."""
    if db is not None:
        return await conversation_checkpointer(
            str(conversation.id), ctx, db=db, saver=saver, goes_on=goes_on, without=without
        )
    require_row_scope((conversation.tenant_id, conversation.org_id, conversation.user_id), ctx)
    if conversation.memory_external_content_at is not None:
        raise conversation_not_found()
    return saver()
