"""The leader check job of tool connection waits (2-5).

Each tick claims up to 20 due waits of a company (``verifying`` or ``continuing``,
``available_at`` reached, lease free or expired) with ``FOR UPDATE SKIP LOCKED``,
writes a 60-second lease with a new ``lease_token`` and commits at once. The checks then
run outside any wait row lock, so a credential change asking for a check never waits for
one (2-A3). Every later change is made under ``id``, the claimed status and the
``lease_token``: a late or second job changes nothing (2-A8b, 2-A2).

1. The wait's user is rebuilt as an ``OrgContext``; without the membership the wait is
   ``superseded``.
2. Target check, in a read transaction before the wait row is locked (the protection
   reads never lock the conversation): an input wait's input is still pending, a retry
   wait's failed run is still the conversation's latest, a checkpoint wait's run is still
   the interrupted run to resume with each of its auth slots pending at its attempt, and
   the conversation is not protected. Otherwise ``superseded``, and the queue is woken
   (2-A19b).
3. Requirement check (``verifying`` only): the requirements are rebuilt from the agent's
   current configuration (2-A25), each through ``inspect_requirement``.
4. Finish, in a new transaction: all resolved releases an input wait and wakes its
   queue, or moves a retry/checkpoint wait to ``continuing`` with a new lease (a
   checkpoint wait only once a check was asked for since it was recorded); an
   unresolved item returns the wait to ``waiting`` unless a check request came during
   the check (``check_seq`` moved); only transient trouble retries in 30 seconds, and
   the third time in a row returns it to ``waiting`` (``check_unavailable``).
5. Server submission of a ``continuing`` retry or checkpoint wait through the browser's
   command path (``submit_continuation``); a failure is classified under the lease
   (``submission_failed``).

A wait row lock is never held while another lock is taken (2-5 lock order).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Final, Protocol

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.identity import (
    AgentRunIdentity,
    AgentRunSource,
    derive_child_agent_run_identity,
    make_agent_runtime_name,
    resolve_agent_run_identity,
)
from app.authz import tool_blocks
from app.authz.client import AuthzUnavailable
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.conversation_scope import resolve_conversation_actor
from app.authz.org_context import OrgContext
from app.authz.registration_state import registered
from app.authz.runtime_access_planner import RuntimeAccessPlan, child_link_required
from app.conversation_gate.decisions import GateRejected
from app.credentials import connection_requirements as requirements
from app.credentials.oauth_refresh import company_keys_after_transaction
from app.database import SessionTenant, async_session, tenant_session
from app.database_errors import CONNECTION_ERRORS, connection_lost, connection_out_of_step
from app.error_codes import agent_not_found
from app.exceptions import AppError, ConflictError
from app.guardrails.pinning import queue_admission_policy
from app.mcp import review
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.tool_connection_wait import ToolConnectionWait
from app.models.user import User
from app.services import conversation_run_service
from app.services.ag_ui_pending_checkpoint import (
    CheckpointUnavailable,
    PendingCheckpoint,
    read_pending_checkpoint,
)
from app.services.ag_ui_server_submission import (
    ContinuingWait,
    WaitNotContinuing,
    resume_command,
    retry_command,
    submit_server_ag_ui_command,
)
from app.services.authorized_runtime import plan_authorized_runtime
from app.services.conversation_agent_context import load_execution_conversation
from app.services.conversation_continuation_gate import require_unprotected_resume
from app.services.conversation_run_queue_worker import dispatch_next_for_conversation
from app.services.conversation_run_queue_worker_metadata import queue_current_user
from app.services.runtime_links import runnable_agent
from app.services.tool_connection_wait_open import auth_slot_requirements, changed_since_start
from app.services.tool_connection_wait_store import set_requirements

logger = logging.getLogger(__name__)

LEASE: Final = timedelta(seconds=60)
TRANSIENT_DELAY: Final = timedelta(seconds=30)
TRANSIENT_LIMIT: Final = 3
SUBMIT_FAILURE_LIMIT: Final = 5
SUBMIT_RETRY_DELAY: Final = timedelta(seconds=60)
CLAIM_LIMIT: Final = 20
DUE: Final = ("verifying", "continuing")

type ResourceKey = tuple[str, str]


@dataclass(frozen=True, slots=True)
class ClaimedWait:
    id: uuid.UUID
    token: uuid.UUID
    seq: int
    """``check_seq`` at the claim: a check request during the check moves it."""
    status: str
    target_kind: str
    tenant_id: uuid.UUID
    conversation_id: uuid.UUID
    user_id: uuid.UUID
    input_id: uuid.UUID | None
    source_run_id: uuid.UUID | None
    requirements: tuple[dict[str, Any], ...]
    slots: tuple[dict[str, Any], ...] = ()
    """A checkpoint wait's auth interrupts: ``interrupt_id``, ``auth_request_id``, ``attempt``."""
    recorded: tuple[dict[str, Any], ...] = ()
    """A checkpoint wait's requirements as its pending auth interrupts ask for them, read
    with the target check: all of them are checked, not only what ``requirements`` still
    shows (S02). Empty: the stored requirements."""


class WaitTarget(Protocol):
    """What the target check reads of a wait."""

    @property
    def target_kind(self) -> str: ...
    @property
    def conversation_id(self) -> uuid.UUID: ...
    @property
    def input_id(self) -> uuid.UUID | None: ...
    @property
    def source_run_id(self) -> uuid.UUID | None: ...
    @property
    def slots(self) -> Sequence[Mapping[str, Any]]: ...


@dataclass(frozen=True, slots=True)
class CheckOutcome:
    remaining: tuple[dict[str, Any], ...] = ()
    """The requirements still open (internal form)."""
    open: int = 0
    """Items not resolved (a transient one may have no requirement to keep)."""
    transient_only: bool = False
    changed: bool = False
    """A checkpoint wait's connection changed since its run started (``changed_since_start``):
    the check request its first check needs, also when the change's own request came
    before the wait was committed (S05)."""

    @property
    def resolved(self) -> bool:
        return self.open == 0


def _clear_lease(wait: ToolConnectionWait) -> None:
    wait.lease_until = None
    wait.lease_token = None


def _to_waiting(wait: ToolConnectionWait, outcome: str) -> None:
    wait.status = "waiting"
    wait.last_outcome = outcome
    _clear_lease(wait)


async def claim_due_waits(
    db: AsyncSession, tenant_id: uuid.UUID, *, limit: int = CLAIM_LIMIT
) -> list[ClaimedWait]:
    """Lease the company's due waits and commit at once.

    A ``continuing`` wait claimed again with a lease still written lost its submission
    without a result: that counts as a failed submission, and the fifth returns it to
    ``waiting`` without submitting (``continue_unavailable``, 2-A20d). A retryable
    submission error clears the lease, so it is not counted twice. A ``verifying`` wait past
    ``expires_at`` is left to the cleanup, however many the cleanup has still to end.
    """
    now = utc_now_naive()
    rows = list(
        await db.scalars(
            select(ToolConnectionWait)
            .where(
                ToolConnectionWait.tenant_id == tenant_id,
                ToolConnectionWait.status.in_(DUE),
                ToolConnectionWait.available_at <= now,
                or_(
                    ToolConnectionWait.lease_until.is_(None),
                    ToolConnectionWait.lease_until < now,
                ),
                or_(
                    ToolConnectionWait.status == "continuing",
                    ToolConnectionWait.expires_at > now,
                ),
            )
            .order_by(ToolConnectionWait.available_at, ToolConnectionWait.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
    )
    claimed: list[ClaimedWait] = []
    for wait in rows:
        if wait.status == "continuing" and wait.lease_until is not None:
            wait.submit_failures += 1
            if wait.submit_failures >= SUBMIT_FAILURE_LIMIT:
                _to_waiting(wait, "continue_unavailable")
                continue
        token = uuid.uuid4()
        wait.lease_token = token
        wait.lease_until = now + LEASE
        claimed.append(
            ClaimedWait(
                id=wait.id,
                token=token,
                seq=wait.check_seq,
                status=wait.status,
                target_kind=wait.target_kind,
                tenant_id=wait.tenant_id,
                conversation_id=wait.conversation_id,
                user_id=wait.user_id,
                input_id=wait.input_id,
                source_run_id=wait.source_run_id,
                requirements=tuple(
                    dict(item) for item in wait.requirements or [] if isinstance(item, Mapping)
                ),
                slots=tuple(dict(slot) for slot in wait.slots or [] if isinstance(slot, Mapping)),
            )
        )
    await db.commit()
    return claimed


async def _locked(db: AsyncSession, claimed: ClaimedWait) -> ToolConnectionWait | None:
    """The wait row, only while it is still this job's claim."""
    return await db.scalar(
        select(ToolConnectionWait)
        .where(
            ToolConnectionWait.id == claimed.id,
            ToolConnectionWait.status == claimed.status,
            ToolConnectionWait.lease_token == claimed.token,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def _supersede(db: AsyncSession, claimed: ClaimedWait, why: str) -> bool:
    wait = await _locked(db, claimed)
    if wait is not None:
        wait.status = "superseded"
        _clear_lease(wait)
        logger.info("tool connection wait superseded wait_id=%s reason=%s", claimed.id, why)
    await db.commit()
    return wait is not None


async def _protected(
    db: AsyncSession, queued: ConversationRunInput, context: OrgContext, source: str
) -> bool:
    """The same rule as ``require_unprotected_input`` without locking the conversation:
    the input's admission pin, then today's web input policy."""
    try:
        policy = await queue_admission_policy(db, queued, context, conversation_source=source)
    except GateRejected:
        return True
    return policy is not None


def _attempt(value: object) -> object:
    return value.get("attempt", 1) if isinstance(value, Mapping) else None


def slots_pending(pending: PendingCheckpoint, slots: Sequence[Mapping[str, Any]]) -> bool:
    """Each auth slot of the wait is still a pending ``auth_required`` interrupt at the
    attempt the wait recorded. Other pending interrupts do not count (3-A5b)."""
    values = {item["id"]: item["value"] for item in pending.interrupts}
    return bool(slots) and all(
        pending.native_kinds.get(str(slot.get("interrupt_id"))) == "auth_required"
        and _attempt(values.get(str(slot.get("interrupt_id")))) == slot.get("attempt")
        for slot in slots
    )


async def checkpoint_target(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID | None,
    slots: Sequence[Mapping[str, Any]],
) -> tuple[Conversation, ConversationRun, PendingCheckpoint] | None:
    """A checkpoint wait's run, if a resume would still answer it: the conversation's
    latest interrupted run with no resume after it (the parent the resume verification
    picks), an unprotected conversation (``require_unprotected_resume``, which locks
    nothing) and every auth slot pending at its attempt. A checkpoint read that fails is
    raised (``CheckpointUnavailable``): the wait is checked again later."""
    conversation = await db.scalar(
        select(Conversation)
        .where(Conversation.id == conversation_id)
        .execution_options(populate_existing=True)
    )
    if conversation is None or run_id is None:
        return None
    readable = await conversation_run_service.readable_conversation_run_ids(
        db, conversation, context
    )
    run = await conversation_run_service.get_latest_interrupted_run(
        db, conversation_id=conversation.id, context=context, readable_run_ids=readable
    )
    if run is None or run.id != run_id:
        return None
    try:
        await require_unprotected_resume(db, conversation, context, run)
    except (GateRejected, ConflictError):
        return None
    pending = await read_pending_checkpoint(
        db,
        conversation=conversation,
        context=context,
        parent_run=run,
        raise_on_unavailable=True,
        goes_on=True,
    )
    if pending is None or not slots_pending(pending, slots):
        return None
    return conversation, run, pending


async def target_open(db: AsyncSession, context: OrgContext, claimed: WaitTarget) -> bool:
    """Whether the wait's target can still be continued (2-5, step 2)."""
    if claimed.target_kind == "checkpoint":
        target = await checkpoint_target(
            db, context, claimed.conversation_id, claimed.source_run_id, claimed.slots
        )
        return target is not None
    conversation = await db.scalar(
        select(Conversation)
        .where(Conversation.id == claimed.conversation_id)
        .execution_options(populate_existing=True)
    )
    queued = await db.scalar(
        select(ConversationRunInput)
        .where(
            ConversationRunInput.id == claimed.input_id,
            ConversationRunInput.conversation_id == claimed.conversation_id,
        )
        .execution_options(populate_existing=True)
    )
    if (
        conversation is None
        or queued is None
        or conversation.agent_id is None
        or conversation.agent_id != queued.agent_id
    ):
        return False
    if claimed.target_kind == "input" and queued.status != "pending":
        return False
    if claimed.target_kind == "retry":
        latest = await db.scalar(
            select(ConversationRun.id)
            .where(
                ConversationRun.conversation_id == claimed.conversation_id,
                private_run_predicate(context),
            )
            .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
            .limit(1)
        )
        if latest != claimed.source_run_id:
            return False
    return not await _protected(db, queued, context, conversation.source)


def _key(item: Mapping[str, Any]) -> ResourceKey | None:
    resource = item.get("resource")
    if not isinstance(resource, Mapping) or not resource.get("type") or not resource.get("id"):
        return None
    return str(resource["type"]), str(resource["id"])


@dataclass(frozen=True, slots=True)
class _Links:
    """One agent of the run tree: the root, or a linked subagent with its own subject."""

    plan: RuntimeAccessPlan
    required: dict[ResourceKey, tuple[Any, list[str]]]
    """Required tools and MCP servers now: the row and its tool names."""
    skills: dict[ResourceKey, dict[str, Any] | None]
    """Linked skills now: the link's own settings, which the run reads the keys with."""


async def _agent_links(
    db: AsyncSession, context: OrgContext, plan: RuntimeAccessPlan, identity: AgentRunIdentity
) -> _Links:
    """One agent's links with ``build_tools_config``'s filters and readiness ``required``."""
    found: dict[ResourceKey, tuple[Any, list[str]]] = {}
    for link in plan.tool_links:
        tool = link.tool
        if tool is None or not tool.enabled or not registered(tool):
            continue
        if plan.required_of("tool", link.tool_id, link.required):
            found[("tool", str(tool.id))] = (tool, [tool.name])
    mcp_links = list(plan.mcp_tool_links)
    blocked = await tool_blocks.blocked_tool_ids(
        db,
        context.org_id,
        identity.caller_user_id or identity.agent_owner_user_id,
        [link.mcp_tool.id for link in mcp_links if link.mcp_tool is not None],
    )
    servers: dict[ResourceKey, tuple[Any, list[str], bool]] = {}
    for link in mcp_links:
        mcp_tool = link.mcp_tool
        if mcp_tool is None or not review.is_usable(mcp_tool) or mcp_tool.server is None:
            continue
        if mcp_tool.id in blocked or not registered(mcp_tool.server):
            continue
        key = ("mcp_server", str(mcp_tool.server.id))
        server, names, required = servers.get(key, (mcp_tool.server, [], False))
        servers[key] = (
            server,
            [*names, mcp_tool.name],
            required or plan.required_of("mcp_tool", link.mcp_tool_id, link.required),
        )
    for key, (server, names, required) in servers.items():
        if required:
            found[key] = (server, names)
    skills = {
        ("skill", str(link.skill_id)): link.config if isinstance(link.config, dict) else None
        for link in plan.skill_links
    }
    return _Links(plan, found, skills)


async def _current_links(
    db: AsyncSession, context: OrgContext, conversation_id: uuid.UUID
) -> list[_Links]:
    """The run tree's links as a chat start resolves them now: the root agent, then each
    linked subagent under its derived identity, its links required only when its parent
    link is (``prepare_authorized_runtime(child, root=False)``)."""
    conversation = await load_execution_conversation(db, conversation_id, context)
    if conversation.agent is None:
        raise agent_not_found()
    agent = await runnable_agent(db, conversation.agent, context)
    identity = resolve_agent_run_identity(
        agent_id=agent.id,
        agent_owner_user_id=agent.user_id,
        runtime_name=agent.runtime_name or make_agent_runtime_name(agent.id),
        identity_mode=agent.identity_mode,
        source=AgentRunSource.CHAT,
        caller_user_id=context.user_id,
    )
    plan = await plan_authorized_runtime(agent, context=context, identity=identity)
    tree = [await _agent_links(db, context, plan, identity)]
    for link in plan.sub_agent_links:
        child = link.sub_agent
        if child is None:
            continue
        child_identity = derive_child_agent_run_identity(identity, child)
        child_plan = await plan_authorized_runtime(
            child,
            context=context,
            identity=child_identity,
            root=False,
            parent_required=child_link_required(plan, link),
        )
        tree.append(await _agent_links(db, context, child_plan, child_identity))
    return tree


async def current_requirements(
    db: AsyncSession, context: OrgContext, claimed: ClaimedWait
) -> CheckOutcome:
    """Check the wait's requirements against the agent's current configuration (2-5, 3).

    Input and retry waits recompute what is required over the run tree (the root agent
    and its subagents, each as its own run account): a tool removed or made optional
    since counts as resolved, a newly required one that is not connected is added
    (2-A25). A checkpoint wait checks every requirement its pending auth interrupts ask
    for (``recorded``), else the requirements it stored.
    """
    stored = [dict(item) for item in claimed.requirements]
    try:
        tree = await _current_links(db, context, claimed.conversation_id)
    except (AuthzUnavailable, *CONNECTION_ERRORS) as error:
        logger.warning("tool connection check unavailable wait_id=%s: %s", claimed.id, error)
        return _unavailable(claimed)
    except (AppError, HTTPException) as error:
        if _authz_down(error):
            logger.warning("tool connection check unavailable wait_id=%s: %s", claimed.id, error)
            return _unavailable(claimed)
        logger.info("tool connection check refused wait_id=%s: %s", claimed.id, error)
        return CheckOutcome(tuple(stored), max(len(stored), 1))
    by_key = {key: item for item in stored if (key := _key(item)) is not None}
    checks: list[tuple[_Links, dict[str, Any] | None, ResourceKey, Any, Sequence[str]]] = []
    if claimed.target_kind == "checkpoint":
        asked = [dict(item) for item in claimed.recorded] or list(by_key.values())
        checks = [
            (tree[0], item, key, None, item.get("tool_names") or ())
            for item in asked
            if (key := _key(item)) is not None
        ]
    else:
        for links in tree:
            checks += [
                (links, by_key.get(key), key, row, names)
                for key, (row, names) in links.required.items()
            ]
            checks += [
                (links, item, key, None, ()) for key, item in by_key.items() if key in links.skills
            ]
    remaining: dict[tuple[ResourceKey, object], dict[str, Any]] = {}
    verdicts: list[str] = []
    for links, item, key, row, names in checks:
        probe = item or {"resource": {"type": key[0], "id": key[1]}}
        checked = await requirements.inspect_requirement(
            db,
            links.plan.subject,
            probe,
            decided=links.plan.decided,
            row=row,
            tool_names=names,
            skill_config=links.skills.get(key),
        )
        if checked.verdict == "resolved":
            continue
        found = list(checked.found) or ([item] if item is not None else [])
        if not found and checked.verdict != "transient":
            continue
        for entry in found:
            remaining.setdefault((_key(entry) or key, entry.get("subject_user_id")), entry)
        verdicts.append(checked.verdict)
    return CheckOutcome(
        tuple(remaining.values()),
        len(verdicts),
        transient_only=bool(verdicts) and all(verdict == "transient" for verdict in verdicts),
    )


def _authz_down(error: Exception) -> bool:
    """The planner turns an authorization outage into ``authz_unavailable`` (transient)."""
    return isinstance(error, AppError) and error.code == "authz_unavailable"


def _unavailable(claimed: ClaimedWait) -> CheckOutcome:
    """Transient trouble before any requirement could be checked: keep what is stored."""
    stored = tuple(dict(item) for item in claimed.requirements)
    return CheckOutcome(stored, max(len(stored), 1), transient_only=True)


def _keep_owner_notices(
    current: object, updated: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """``updated`` with the ``owner_notified`` marks the wait already has (2-A20i)."""
    notified: set[tuple[ResourceKey, str]] = set()
    for item in current if isinstance(current, list) else ():
        connect = item.get("connect") if isinstance(item, Mapping) else None
        key = _key(item) if isinstance(item, Mapping) else None
        if key is not None and isinstance(connect, Mapping) and connect.get("owner_notified"):
            notified.add((key, str(connect.get("credential_id"))))
    out = []
    for item in updated:
        copy = dict(item)
        connect = copy.get("connect")
        key = _key(copy)
        if (
            isinstance(connect, Mapping)
            and key is not None
            and (key, str(connect.get("credential_id"))) in notified
        ):
            copy["connect"] = {**connect, "owner_notified": True}
        out.append(copy)
    return out


async def finish_check(
    db: AsyncSession, claimed: ClaimedWait, outcome: CheckOutcome
) -> uuid.UUID | None:
    """Apply a check's result to a still-claimed ``verifying`` wait (2-5, step 4).

    Returns the new lease token when the wait moved to ``continuing``.

    A checkpoint wait no check was asked for since it was recorded (``check_seq`` 0)
    returns to ``waiting`` even when its requirements resolve: its run was refused with
    the connection the check finds in place, so resuming would meet the same refusal
    and record the next wait, without end (3-5). A connection change or the card's
    check asks for the check that resumes it (3-A12); so does a connection changed
    since the run started (``outcome.changed``), whose own request found no wait yet.

    A wait that expired during its check is neither released nor continued: its lease is
    cleared and the cleanup ends it (2-A11).
    """
    wait = await _locked(db, claimed)
    if wait is None:
        await db.rollback()
        return None
    now = utc_now_naive()
    wait.last_checked_at = now
    logger.info(
        "metric=tool_connection_wait_checked wait_id=%s kind=%s outcome=%s",
        claimed.id,
        wait.target_kind,
        "resolved" if outcome.resolved else "transient" if outcome.transient_only else "unresolved",
    )
    if outcome.resolved and wait.expires_at <= now:
        _clear_lease(wait)
        await db.commit()
        return None
    if (
        outcome.resolved
        and wait.target_kind == "checkpoint"
        and wait.check_seq == 0
        and not outcome.changed
    ):
        wait.status = "waiting"
        wait.transient_streak = 0
        _clear_lease(wait)
        await db.commit()
        return None
    if outcome.resolved:
        wait.transient_streak = 0
        if wait.target_kind == "input":
            wait.status = "released"
            wait.continuation = "dispatched"
            wait.continuation_input_id = wait.input_id
            _clear_lease(wait)
            await db.commit()
            await wake_queue(claimed.conversation_id)
            return None
        token = uuid.uuid4()
        wait.status = "continuing"
        wait.lease_token = token
        wait.lease_until = now + LEASE
        wait.submit_failures = 0
        await db.commit()
        return token
    _clear_lease(wait)
    requested = wait.check_seq != claimed.seq
    if not outcome.transient_only:
        if not requested:
            wait.status = "waiting"
            wait.transient_streak = 0
            wait.last_outcome = "unresolved"
            await set_requirements(
                db, wait, _keep_owner_notices(wait.requirements, outcome.remaining)
            )
    elif not requested:
        wait.transient_streak += 1
        wait.available_at = now + TRANSIENT_DELAY
        if wait.transient_streak >= TRANSIENT_LIMIT:
            wait.status = "waiting"
            wait.last_outcome = "check_unavailable"
            if outcome.remaining:
                await set_requirements(
                    db, wait, _keep_owner_notices(wait.requirements, outcome.remaining)
                )
    await db.commit()
    return None


async def wake_queue(conversation_id: uuid.UUID) -> None:
    """Start the released input; the queue recovery job does it when this fails."""
    try:
        await dispatch_next_for_conversation(conversation_id)
    except Exception as error:
        logger.warning(
            "tool connection wait wake failed conversation_id=%s: %s",
            conversation_id,
            type(error).__name__,
        )


async def _checkpoint_resume(
    db: AsyncSession, context: OrgContext, claimed: ClaimedWait, token: uuid.UUID
) -> dict[str, object] | None:
    """3-2: the resume command of a ``continuing`` checkpoint wait, from the pending
    checkpoint read again, or ``None`` once the wait is settled without one.

    Every remaining interrupt is one of the wait's auth slots at its attempt: each is
    answered ``retry`` at that attempt, as the in-run card does. Approval or question
    interrupts remain too: ``released`` with ``awaiting_other_slots`` and no submission,
    as connecting does not answer them (D7, 3-A4); the user's own answer carries the
    auth retry. A slot that is gone or at another attempt, or an auth interrupt the wait
    does not hold: ``superseded``."""
    try:
        target = await checkpoint_target(
            db, context, claimed.conversation_id, claimed.source_run_id, claimed.slots
        )
    except CheckpointUnavailable as error:
        await db.rollback()
        await submission_failed(db, claimed, token, error)
        return None
    if target is None:
        await db.rollback()
        await _end_continuing(db, claimed, token, "superseded", "target")
        return None
    conversation, _run, pending = target
    attempts = {str(slot.get("interrupt_id")): slot.get("attempt") for slot in claimed.slots}
    others = [item["id"] for item in pending.interrupts if item["id"] not in attempts]
    if others:
        await db.rollback()
        if all(pending.native_kinds.get(ident) == "auth_required" for ident in others):
            await _end_continuing(db, claimed, token, "superseded", "slots")
            return None
        wait = await _continuing(db, claimed, token)
        if wait is None:
            await db.rollback()
            return None
        wait.status = "released"
        wait.continuation = "awaiting_other_slots"
        _clear_lease(wait)
        logger.info("tool connection wait awaits other answers wait_id=%s", claimed.id)
        await db.commit()
        return None
    entries = [
        {
            "interruptId": item["id"],
            "status": "resolved",
            "payload": {
                "decisions": [
                    {"type": "respond", "message": "retry", "attempt": attempts[item["id"]]}
                ]
            },
        }
        for item in pending.interrupts
    ]
    return resume_command(conversation.id, claimed.id, entries)


async def submit_continuation(
    db: AsyncSession, context: OrgContext, claimed: ClaimedWait, token: uuid.UUID
) -> None:
    """Step 5: the server submission of a ``continuing`` wait (2-5, D13).

    The command goes through the browser's command path under the wait's own run ID
    (``connection_run_id``), and its admission transaction releases the wait: a retry
    wait's failed input is retried at its place in the queue (2-4); a checkpoint wait's
    run is resumed (``_checkpoint_resume``, 3-2), the resume run's parent being that run.
    """
    conversation = await db.get(Conversation, claimed.conversation_id, populate_existing=True)
    owner = await db.get(User, claimed.user_id)
    queue_order = None
    if claimed.target_kind == "checkpoint":
        if conversation is None or owner is None:
            await db.rollback()
            await _end_continuing(db, claimed, token, "superseded", "target")
            return
        command = await _checkpoint_resume(db, context, claimed, token)
        if command is None:
            return
    else:
        original = (
            await db.get(ConversationRunInput, claimed.input_id, populate_existing=True)
            if claimed.input_id is not None
            else None
        )
        if conversation is None or original is None or owner is None:
            await db.rollback()
            await _end_continuing(db, claimed, token, "superseded", "target")
            return
        command = retry_command(conversation.id, claimed.id, original.id)
        queue_order = (original.priority, original.position)
    try:
        await submit_server_ag_ui_command(
            db,
            context=context,
            user=queue_current_user(owner),
            conversation=conversation,
            run_input=command,
            wait=ContinuingWait(claimed.id, token),
            queue_order=queue_order,
        )
    except WaitNotContinuing:
        logger.info("tool connection wait submission rolled back wait_id=%s", claimed.id)
    except Exception as error:
        await db.rollback()
        await submission_failed(db, claimed, token, error)


def _status(error: BaseException) -> int | None:
    if isinstance(error, AppError):
        return error.status
    if isinstance(error, HTTPException):
        return error.status_code
    return None


def _retryable(error: BaseException) -> bool:
    """A usage limit, a retryable 503 (authorization unavailable included), a database
    connection that was lost or is out of step, or a checkpoint that could not be read: the
    same command can succeed later, and an admission that committed released the wait, so a
    retry submits nothing twice."""
    if (
        isinstance(error, (AuthzUnavailable, OperationalError, CheckpointUnavailable))
        or connection_lost(error)
        or connection_out_of_step(error)
    ):
        return True
    status = _status(error)
    if status == 429:
        return True
    details = error.details if isinstance(error, AppError) else None
    return status == 503 and not (
        isinstance(details, Mapping) and details.get("retryable") is False
    )


_PERMANENT: Final = frozenset({404, 409, 422})
"""Not the latest run (404), not retryable (409), a run ID conflict (409), a refusal of
the protection gate or a protected conversation (422)."""


def permanent_refusal(error: BaseException) -> bool:
    """A refusal the same command meets again (``_PERMANENT``)."""
    return _status(error) in _PERMANENT


async def submission_failed(
    db: AsyncSession, claimed: ClaimedWait, token: uuid.UUID, error: BaseException
) -> None:
    """Classify a failed submission, first match wins (2-5), under the claim's lease.

    1. Connection requirements in the error: only transient ones retry like 4.; otherwise
       the wait returns to ``waiting`` with the new requirements (``unresolved``).
    2. Retryable: stay ``continuing`` 60 seconds later, lease cleared; the fifth failure
       in a row returns to ``waiting`` (``continue_unavailable``).
    3. A permanent refusal, or anything not classified (logged): ``superseded``.
    """
    found = requirements.connection_error(error)
    items = requirements.requirements_of(found) if found is not None else []
    if items and not all(item.get("reason") == "transient" for item in items):
        wait = await _continuing(db, claimed, token)
        if wait is None:
            await db.rollback()
            return
        _to_waiting(wait, "unresolved")
        wait.transient_streak = 0
        await set_requirements(db, wait, _keep_owner_notices(wait.requirements, items))
        await db.commit()
        return
    if items or _retryable(error):
        wait = await _continuing(db, claimed, token)
        if wait is None:
            await db.rollback()
            return
        wait.submit_failures += 1
        _clear_lease(wait)
        if wait.submit_failures >= SUBMIT_FAILURE_LIMIT:
            _to_waiting(wait, "continue_unavailable")
        else:
            wait.available_at = utc_now_naive() + SUBMIT_RETRY_DELAY
        logger.info(
            "tool connection wait submission retries wait_id=%s: %s",
            claimed.id,
            getattr(error, "code", type(error).__name__),
        )
        await db.commit()
        return
    code = getattr(error, "code", None) or _status(error) or type(error).__name__
    why = "refused" if permanent_refusal(error) else f"unclassified:{code}"
    await _end_continuing(db, claimed, token, "superseded", why)


async def _continuing(
    db: AsyncSession, claimed: ClaimedWait, token: uuid.UUID
) -> ToolConnectionWait | None:
    """The wait row, only while it is still continuing under ``token``."""
    return await db.scalar(
        select(ToolConnectionWait)
        .where(
            ToolConnectionWait.id == claimed.id,
            ToolConnectionWait.status == "continuing",
            ToolConnectionWait.lease_token == token,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def _end_continuing(
    db: AsyncSession, claimed: ClaimedWait, token: uuid.UUID, status: str, why: str
) -> None:
    wait = await _continuing(db, claimed, token)
    if wait is None:
        await db.rollback()
        return
    wait.status = status
    from app.services.execution_contract.chat import end_retry

    await end_retry(db, wait)
    _clear_lease(wait)
    logger.info("tool connection wait %s wait_id=%s reason=%s", status, claimed.id, why)
    await db.commit()
    await wake_queue(claimed.conversation_id)


async def _changed(db: AsyncSession, context: OrgContext, claimed: ClaimedWait) -> bool:
    """``changed_since_start`` for a checkpoint wait's run, read after its check: a
    connection that committed before then is seen here, a later one asks for a check of
    the committed wait."""
    run = await db.get(ConversationRun, claimed.source_run_id) if claimed.source_run_id else None
    return run is not None and await changed_since_start(
        db, context=context, run=run, items=claimed.recorded or claimed.requirements
    )


async def process_claimed_wait(claimed: ClaimedWait) -> None:
    """Steps 1 to 5 for one claimed wait, in the wait user's company session."""
    scope = SessionTenant(claimed.tenant_id, claimed.user_id)
    async with tenant_session(scope, maker=async_session) as db:
        try:
            context = await resolve_conversation_actor(db, claimed.conversation_id, claimed.user_id)
            if claimed.target_kind == "checkpoint":
                target = await checkpoint_target(
                    db, context, claimed.conversation_id, claimed.source_run_id, claimed.slots
                )
                still_open = target is not None
                asked = (
                    auth_slot_requirements(
                        target[2],
                        requester_user_id=context.user_id,
                        interrupt_ids={str(slot.get("interrupt_id")) for slot in claimed.slots},
                    )
                    if target is not None
                    else None
                )
                if asked is not None:
                    claimed = replace(claimed, recorded=tuple(asked[1]))
            else:
                still_open = await target_open(db, context, claimed)
        except AppError as error:
            await db.rollback()
            if not _authz_down(error):
                if error.status in (403, 404):
                    await _supersede(db, claimed, "membership")
                    return
                raise
            logger.warning("tool connection check unavailable wait_id=%s: %s", claimed.id, error)
            if claimed.status == "verifying":
                await finish_check(db, claimed, _unavailable(claimed))
            return
        except (AuthzUnavailable, CheckpointUnavailable, *CONNECTION_ERRORS) as error:
            await db.rollback()
            logger.warning(
                "tool connection check unavailable wait_id=%s: %s", claimed.id, type(error).__name__
            )
            if claimed.status == "verifying":
                await finish_check(db, claimed, _unavailable(claimed))
            return
        if not still_open:
            await db.rollback()
            if await _supersede(db, claimed, "target"):
                await wake_queue(claimed.conversation_id)
            return
        await db.rollback()
        token = claimed.token
        if claimed.status == "verifying":
            async with company_keys_after_transaction():
                try:
                    outcome = await current_requirements(db, context, claimed)
                    if (
                        outcome.resolved
                        and claimed.target_kind == "checkpoint"
                        and claimed.seq == 0
                    ):
                        outcome = replace(outcome, changed=await _changed(db, context, claimed))
                finally:
                    await db.rollback()
            continued = await finish_check(db, claimed, outcome)
            if continued is None:
                return
            token = continued
        await submit_continuation(db, context, claimed, token)


__all__ = [
    "CLAIM_LIMIT",
    "LEASE",
    "SUBMIT_FAILURE_LIMIT",
    "SUBMIT_RETRY_DELAY",
    "TRANSIENT_DELAY",
    "TRANSIENT_LIMIT",
    "CheckOutcome",
    "ClaimedWait",
    "WaitTarget",
    "checkpoint_target",
    "claim_due_waits",
    "current_requirements",
    "finish_check",
    "permanent_refusal",
    "process_claimed_wait",
    "slots_pending",
    "submission_failed",
    "submit_continuation",
    "target_open",
    "wake_queue",
]
