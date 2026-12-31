"""Create the wait that holds a chat request until its tool connection is in place.

The start stage (2-2) waits the new pending input; the worker stage (2-3) waits the failed
input the server retries; an interrupted run's pending ``auth_required`` interrupts wait
for the server's resume (3-1). A new wait is ``verifying`` and due now (2-A30): a
connection finished in another tab while the request was being saved found no row to
wake, so the first check resolves it. A checkpoint wait's first check does not resume
its run unless a check was asked for since (``finish_check``).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC
from typing import Any, Final, Literal

from fastapi import Request
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import QueryParams

from app.agent_runtime.conversation_checkpointer import require_conversation_thread
from app.agent_runtime.memory_paths import origin_run, origin_run_path
from app.authz.conversation_run_scope import owned_run_predicate
from app.authz.credential_binding_scope import my_bindings
from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_locks import lock_query
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.scoping import private_scope_predicate
from app.authz.skill_binding_scope import skill_binding_scope_predicate
from app.conversation_gate.decisions import GateRejected
from app.credentials import connection_requirements as requirements
from app.credentials.mcp_oauth_step_up import merge_scopes
from app.database import async_session, tenant_session
from app.exceptions import ConflictError
from app.models.conversation import (
    AGENT_BUILDER_SOURCE,
    INDEPENDENT_JOB_SOURCE,
    ROOM_SOURCE,
    Conversation,
)
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.credential import Credential
from app.models.marketplace import SkillCredentialBinding
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.tool_connection_wait import ACTIVE, ToolConnectionWait
from app.services.ag_ui_pending_checkpoint import PendingCheckpoint, read_pending_checkpoint
from app.services.ag_ui_retry import retry_eligible
from app.services.ag_ui_start_input import RETRY_REQUEST_PREFIX
from app.services.conversation_continuation_gate import require_unprotected_resume
from app.services.tool_connection_wait_store import credential_ids, set_requirements

logger = logging.getLogger(__name__)

CONNECTION_WAIT_HEADER: Final = "X-Moldy-Connection-Wait"
"""The browser's ``1`` says it shows a wait card for a start that waits (2-2, 2-A8c). The
browser now sends ``CONNECTION_WAIT_QUERY``; a tab opened before that still sends this
header, so the server and its CORS list keep accepting it."""

CONNECTION_WAIT_QUERY: Final = "connectionWait"
"""The same ``1`` as a query parameter of the start. A cross-origin start that carries it
asks the server's CORS list for no new header, which a server from before the wait
refuses; that server ignores the parameter and answers as stage 1 does."""


def connection_wait_requested(request: Request) -> bool:
    """The browser shows a wait card for this start, by the header or the parameter. A
    request built in the process without a query string has no parameter."""
    query = QueryParams(request.scope.get("query_string", b""))
    return (
        request.headers.get(CONNECTION_WAIT_HEADER) == "1"
        or query.get(CONNECTION_WAIT_QUERY) == "1"
    )


def _new_wait(
    *,
    context: OrgContext,
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID,
    target_kind: Literal["input", "retry", "checkpoint"],
    input_id: uuid.UUID | None,
    source_run_id: uuid.UUID | None = None,
    slots: list[dict[str, Any]] | None = None,
) -> ToolConnectionWait:
    return ToolConnectionWait(
        id=uuid.uuid4(),
        tenant_id=context.tenant_id,
        org_id=context.org_id,
        user_id=context.user_id,
        conversation_id=conversation_id,
        agent_id=agent_id,
        target_kind=target_kind,
        input_id=input_id,
        source_run_id=source_run_id,
        slots=slots,
        status="verifying",
        available_at=utc_now_naive(),
    )


async def _add(
    db: AsyncSession, wait: ToolConnectionWait, items: Sequence[Mapping[str, Any]]
) -> ToolConnectionWait:
    db.add(wait)
    await set_requirements(db, wait, items)
    await db.flush()
    return wait


async def open_input_wait(
    db: AsyncSession,
    *,
    context: OrgContext,
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID,
    input_id: uuid.UUID,
    items: Sequence[Mapping[str, Any]],
) -> ToolConnectionWait:
    """2-2: wait the start's pending input, in the transaction that saves it. Its
    requirements are counted when that transaction commits."""
    requirements.count_on_commit(db.sync_session, items)
    wait = _new_wait(
        context=context,
        conversation_id=conversation_id,
        agent_id=agent_id,
        target_kind="input",
        input_id=input_id,
    )
    return await _add(db, wait, items)


async def _user_retry(db: AsyncSession, conversation_id: uuid.UUID, input_id: uuid.UUID) -> bool:
    """A retry the user pressed. The server's retry has the same request id, so the input a
    wait continued with is the server's (2-A29)."""
    request_id = await db.scalar(
        select(ConversationRunInput.client_request_id).where(ConversationRunInput.id == input_id)
    )
    if request_id is None or not request_id.startswith(RETRY_REQUEST_PREFIX):
        return False
    continued = await db.scalar(
        select(ToolConnectionWait.id)
        .where(
            ToolConnectionWait.conversation_id == conversation_id,
            ToolConnectionWait.continuation_input_id == input_id,
        )
        .limit(1)
    )
    return continued is None


async def _rolled_back(db: AsyncSession, input_id: uuid.UUID) -> bool:
    """The rollback command ended a wait of this input: it runs into the stage 1 card, also
    while a process still has the wait flag on (2-A23)."""
    found = await db.scalar(
        select(ToolConnectionWait.id)
        .where(
            ToolConnectionWait.input_id == input_id,
            ToolConnectionWait.continuation == "rolled_back",
        )
        .limit(1)
    )
    return found is not None


@dataclass(frozen=True, slots=True)
class _RetryTarget:
    """What the check job's target check reads of the retry wait about to open."""

    conversation_id: uuid.UUID
    input_id: uuid.UUID
    source_run_id: uuid.UUID
    target_kind: str = "retry"
    slots: tuple[dict[str, Any], ...] = ()


async def open_retry_wait(
    db: AsyncSession,
    *,
    context: OrgContext,
    conversation_source: str,
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID | None,
    input_id: uuid.UUID,
    run_id: uuid.UUID,
    items: Sequence[Mapping[str, Any]],
) -> uuid.UUID | None:
    """2-3: in the transaction that failed the claimed input and its run for ``items``, wait
    for the server to retry the input once connected. Only with the wait flag, when every
    reason is one connecting fixes, the input could be retried as a new chat turn
    (``retry_eligible``: no goal followup, steer, agent input, resume or run command), the
    conversation is not protected (the check job's target check, which locks nothing), the
    input is not a retry the user pressed and the rollback command did not end a wait of
    it. Returns the new wait's id, else ``None`` (the failed run's card alone, 1-5)."""
    if (
        agent_id is None
        or not requirements.wait_enabled()
        or not requirements.waitable(items)
        or conversation_source in (ROOM_SOURCE, INDEPENDENT_JOB_SOURCE)
        or isinstance(context, RoomExecutionContext)
        or await _user_retry(db, conversation_id, input_id)
        or await _rolled_back(db, input_id)
        or not await retry_eligible(
            db,
            context=context,
            conversation_id=conversation_id,
            agent_id=agent_id,
            input_id=input_id,
        )
    ):
        return None
    from app.services.tool_connection_wait_worker import target_open

    if not await target_open(db, context, _RetryTarget(conversation_id, input_id, run_id)):
        return None
    wait = _new_wait(
        context=context,
        conversation_id=conversation_id,
        agent_id=agent_id,
        target_kind="retry",
        input_id=input_id,
        source_run_id=run_id,
    )
    stored = await _add(db, wait, items)
    item = await db.get(ConversationRunInput, input_id)
    if item and item.execution_request_id:
        from app.services.execution_contract.admission import request_for_run, wait_for

        req = await request_for_run(db, run_id)
        if req and req.state == "running":
            req.state = "waiting"
            await wait_for(db, req, "connection", str(stored.id), str(stored.id), run_id)
            await db.flush()
    return stored.id


async def open_run_retry_wait(
    db: AsyncSession,
    *,
    context: OrgContext,
    conversation: Conversation,
    run: ConversationRun,
    items: Sequence[Mapping[str, Any]],
) -> uuid.UUID | None:
    """2-3 where the run executor fails a launched run for ``items`` (1-5): the run's
    claimed input waits as a failed launch's does (``open_retry_wait``), in the failing
    transition, which holds ``conversation`` locked before the run."""
    claimed = (
        await db.execute(
            select(ConversationRunInput.id, ConversationRunInput.agent_id).where(
                ConversationRunInput.run_id == run.id,
                ConversationRunInput.conversation_id == conversation.id,
                ConversationRunInput.status == "claimed",
            )
        )
    ).one_or_none()
    if claimed is None:
        return None
    return await open_retry_wait(
        db,
        context=context,
        conversation_source=conversation.source,
        conversation_id=conversation.id,
        agent_id=claimed.agent_id,
        input_id=claimed.id,
        run_id=run.id,
        items=items,
    )


def _combined(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One requirement per left-out link and fixing user, with every tool name its
    interrupts named and, when any asked for a scope step-up, every scope they asked for:
    a connection that covers one action's scope must not hide the other's (S02)."""
    out: dict[object, dict[str, Any]] = {}
    for item in items:
        key = (requirements.left_out_key(item), item.get("subject_user_id"))
        held = out.get(key)
        entry = dict(item)
        if held is not None:
            entry["tool_names"] = list(
                dict.fromkeys([*held.get("tool_names", ()), *item.get("tool_names", ())])
            )
            entry["required"] = bool(held.get("required")) or bool(item.get("required"))
            step_ups = [one for one in (held, item) if one.get("reason") == "scope_upgrade"]
            if step_ups:
                connect = dict(step_ups[-1].get("connect") or {})
                asked = " ".join(
                    str((one.get("connect") or {}).get("scope") or "") for one in step_ups
                )
                connect["scope"] = merge_scopes(asked, None)
                entry["reason"] = "scope_upgrade"
                entry["connect"] = connect
        out[key] = entry
    return list(out.values())


def auth_slot_requirements(
    pending: PendingCheckpoint,
    *,
    requester_user_id: uuid.UUID,
    interrupt_ids: Collection[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
    """The slots and requirements of the pending ``auth_required`` interrupts (only
    ``interrupt_ids`` when given), as the run was refused for them. ``None`` when there is
    none, or an item names no resource the check could look at."""
    slots: list[dict[str, Any]] = []
    found: list[dict[str, Any]] = []
    for interrupt in pending.interrupts:
        if pending.native_kinds.get(interrupt["id"]) != "auth_required":
            continue
        if interrupt_ids is not None and interrupt["id"] not in interrupt_ids:
            continue
        value = interrupt["value"]
        reason = value.get("reason")
        asked = [
            requirements.from_guard_item(
                item,
                requester_user_id=requester_user_id,
                reason=reason if isinstance(reason, str) else None,
            )
            for item in value.get("items") or ()
            if isinstance(item, Mapping)
        ]
        if any(
            item["resource"]["type"] == "skill" and item["resource"]["name"] == "image-generation"
            for item in asked
        ):
            return None
        if not asked or not all(item["resource"]["id"] for item in asked):
            return None
        slots.append(
            {
                "interrupt_id": interrupt["id"],
                "auth_request_id": value.get("auth_request_id"),
                "attempt": value.get("attempt", 1),
            }
        )
        found += asked
    return (slots, _combined(found)) if slots else None


async def open_checkpoint_wait(
    db: AsyncSession, *, context: OrgContext, conversation: Conversation, run: ConversationRun
) -> uuid.UUID | None:
    """3-1: one checkpoint wait for the interrupted ``run``'s pending ``auth_required``
    interrupts (3-A2), in the caller's transaction, which holds ``conversation`` locked.

    Only a web chat run of the AG-UI chat router or one of its resume runs: the run's
    source is ``chat`` or ``resume`` and its resume chain starts with a ``chat`` run whose
    path is chat (``origin_run_path``: no origin or ``CHAT``, no API or schedule link), so
    a run resumed once that loses its connection again waits again (3-A12). A protected
    conversation (``require_unprotected_resume``) waits for nothing (3-A11). Each auth
    interrupt is a slot (``interrupt_id``, ``auth_request_id``, ``attempt``); its items
    are the requirements, each checkable by its resource, or no wait at all (the check
    could only resolve it unchecked and resume into the same refusal). The run's active
    wait, when it has one, takes the new slots and requirements instead of a second wait.
    A new wait's requirements are counted when the caller's transaction commits (14.3).
    Returns the wait's id, else ``None`` (the card answers the interrupt itself)."""
    if run.source not in ("chat", "resume") or conversation.agent_id is None:
        return None
    try:
        first = await origin_run(db, run)
        if first is None or first.source != "chat" or await origin_run_path(db, run) != "chat":
            return None
        await require_unprotected_resume(db, conversation, context, run)
    except (GateRejected, ConflictError):
        return None
    pending = await read_pending_checkpoint(
        db, conversation=conversation, context=context, parent_run=run, goes_on=True
    )
    if pending is None:
        return None
    asked = auth_slot_requirements(pending, requester_user_id=context.user_id)
    if asked is None:
        return None
    slots, items = asked
    wait = await db.scalar(
        select(ToolConnectionWait)
        .where(
            ToolConnectionWait.target_kind == "checkpoint",
            ToolConnectionWait.source_run_id == run.id,
            ToolConnectionWait.status.in_(ACTIVE),
            ToolConnectionWait.tenant_id == context.tenant_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    changed = await changed_since_start(db, context=context, run=run, items=items)
    if wait is not None:
        wait.slots = slots
        await set_requirements(db, wait, items)
        if changed:
            wait.check_seq = max(wait.check_seq, 1)
        await db.flush()
        return wait.id
    wait = _new_wait(
        context=context,
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        target_kind="checkpoint",
        input_id=None,
        source_run_id=run.id,
        slots=slots,
    )
    if changed:
        wait.check_seq = 1
    requirements.count_on_commit(db.sync_session, items)
    return (await _add(db, wait, items)).id


async def changed_since_start(
    db: AsyncSession,
    *,
    context: OrgContext,
    run: ConversationRun,
    items: Sequence[Mapping[str, Any]],
) -> bool:
    """Whether a credential the requirements name, or one of the requester's own, changed
    after the refused ``run`` started (``connection_revision``), or the requester connected
    a tool, MCP server or skill since (a key saved long before keeps its revision, S05). A
    change committed between the refusal and the wait's commit asked for a check of no
    wait (D6), so it counts as the check request that lets the first check resume
    (``finish_check``, which asks again); the next run starts after the change, so a
    repeat refusal records a wait with no such change."""
    started = run.started_at or run.created_at
    named = credential_ids(items)
    whose = private_scope_predicate(Credential, context)
    found = await db.scalar(
        select(Credential.id)
        .where(
            Credential.tenant_id == context.tenant_id,
            or_(Credential.id.in_(named), whose) if named else whose,
            Credential.updated_at > started,
        )
        .limit(1)
    )
    if found is not None:
        return True
    since = started.replace(tzinfo=UTC)
    for binding, mine in (
        (ResourceCredentialBinding, my_bindings(context)),
        (SkillCredentialBinding, skill_binding_scope_predicate(context)),
    ):
        bound = await db.scalar(select(binding.id).where(mine, binding.updated_at > since).limit(1))
        if bound is not None:
            return True
    return False


async def record_checkpoint_wait(run_id: uuid.UUID, context: OrgContext) -> uuid.UUID | None:
    """3-1 once the run's ``interrupted`` state committed, beside its approval recording, in
    a session of its own: with the wait, runtime and card flags, the run waits for the
    server's resume (``open_checkpoint_wait``) under the conversation lock, unless a later
    run or the run's resume came first. Reading a chat with team messages takes locks that
    precede the conversation's, so that check comes first. A Room run, an independent job or
    a builder chat does not wait. Best effort: a failure is logged, and the card answers the
    interrupt itself as before the wait."""
    if (
        not requirements.wait_enabled()
        or not requirements.runtime_enabled()
        or isinstance(context, RoomExecutionContext)
    ):
        return None
    try:
        async with tenant_session(context, maker=async_session) as db:
            target = (
                await db.execute(
                    select(Conversation.id, Conversation.source, ConversationRun.created_at)
                    .join(ConversationRun, Conversation.id == ConversationRun.conversation_id)
                    .where(
                        ConversationRun.id == run_id,
                        ConversationRun.status == "interrupted",
                        private_scope_predicate(Conversation, context),
                        private_scope_predicate(ConversationRun, context),
                    )
                )
            ).one_or_none()
            if target is None or target.source in (
                ROOM_SOURCE,
                INDEPENDENT_JOB_SOURCE,
                AGENT_BUILDER_SOURCE,
            ):
                return None
            await require_conversation_thread(db, str(target.id), context, goes_on=True)
            conversation = await lock_query(
                db,
                LockClass.CONVERSATION,
                select(Conversation)
                .where(
                    Conversation.id == target.id,
                    Conversation.source == target.source,
                    private_scope_predicate(Conversation, context),
                )
                .with_for_update()
                .execution_options(populate_existing=True),
            )
            if conversation is None:
                return None
            successor = await db.scalar(
                select(ConversationRun.id)
                .where(
                    ConversationRun.conversation_id == conversation.id,
                    owned_run_predicate(context),
                    ConversationRun.id != run_id,
                    or_(
                        ConversationRun.parent_run_id == run_id,
                        ConversationRun.created_at >= target.created_at,
                    ),
                )
                .limit(1)
            )
            run = await db.scalar(
                select(ConversationRun)
                .where(
                    ConversationRun.id == run_id,
                    ConversationRun.conversation_id == conversation.id,
                    ConversationRun.status == "interrupted",
                    private_scope_predicate(ConversationRun, context),
                )
                .execution_options(populate_existing=True)
            )
            if successor is not None or run is None:
                return None
            wait_id = await open_checkpoint_wait(
                db, context=context, conversation=conversation, run=run
            )
            await db.commit()
            return wait_id
    except Exception:
        logger.exception("tool connection checkpoint wait recording failed run_id=%s", run_id)
        return None


__all__ = [
    "CONNECTION_WAIT_HEADER",
    "CONNECTION_WAIT_QUERY",
    "auth_slot_requirements",
    "changed_since_start",
    "connection_wait_requested",
    "open_checkpoint_wait",
    "open_input_wait",
    "open_retry_wait",
    "open_run_retry_wait",
    "record_checkpoint_wait",
]
