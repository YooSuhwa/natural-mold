"""Fence writes and calls made by a recoverable chat execution generation."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING

from langgraph.errors import GraphBubbleUp
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import noload

from app.authz.conversation_run_scope import owned_run_predicate
from app.authz.execution_pins import CredentialPin
from app.authz.org_context import OrgContext
from app.database import async_session, tenant_session
from app.models.conversation_run import RUN_TERMINAL_STATUSES, ConversationRun, utc_now_naive

if TYPE_CHECKING:
    from app.agent_runtime.runtime_config import AgentConfig


class RunOwnershipLost(GraphBubbleUp, RuntimeError):
    """A worker can no longer act on behalf of this running generation."""


class ExecutionAuthorityUnavailable(RunOwnershipLost):
    """A fresh authorization decision could not be obtained."""


class ExecutionPermissionChanged(RunOwnershipLost):
    """The owner must stop and record a failure, subject to its original fence."""


@dataclass(frozen=True, slots=True)
class RunFence:
    run_id: uuid.UUID
    worker_instance_id: str
    generation: int
    owner_token: uuid.UUID
    tenant: OrgContext
    conversation_id: uuid.UUID
    started_at: datetime | None = None
    contract_version: int | None = None
    credentials: tuple[CredentialPin, ...] = ()
    child_credentials: tuple[tuple[uuid.UUID, tuple[CredentialPin, ...]], ...] = ()

    company_search: bool = False
    child_paths: tuple[tuple[str, uuid.UUID], ...] = ()
    skill_policy_mode: str = "legacy"
    resume_parent: uuid.UUID | None = None
    chat_resume: bool = False
    fork_source: str | None = None

    def matches_chat_resume(self, cfg: AgentConfig, run_id: str | None) -> bool:
        """Only the admitted continuation may deliver a decision to its existing thread."""
        return self.chat_resume and self.matches_thread(cfg, run_id)

    def matches_thread(self, cfg: AgentConfig, run_id: str | None) -> bool:
        ctx = cfg.org_context
        return (
            run_id == str(self.run_id)
            and cfg.thread_id == str(self.conversation_id)
            and ctx.tenant_id == self.tenant.tenant_id
            and ctx.org_id == self.tenant.org_id
            and ctx.user_id == self.tenant.user_id
        )

    def with_config(self, cfg: AgentConfig) -> RunFence:
        from app.authz.execution_pins import credential_pins

        children = cfg.child_spend_models
        return replace(
            self,
            credentials=credential_pins(cfg),
            child_credentials=tuple(
                (child.agent_id, child.credentials) for child in children.values() if child.agent_id
            ),
            child_paths=tuple(
                (f"root/{name}", child.agent_id)
                for name, child in children.items()
                if child.agent_id
            ),
        )

    def pins_for(self, child_agent_id: uuid.UUID | None) -> tuple[CredentialPin, ...]:
        if child_agent_id is None:
            return self.credentials
        children = dict(self.child_credentials)
        if child_agent_id not in children and (children or self.credentials):
            raise ExecutionPermissionChanged("Unbound execution participant")
        return children.get(child_agent_id, ())


_current: ContextVar[RunFence | None] = ContextVar("conversation_run_fence", default=None)


def open_run_session(fence: RunFence) -> AsyncSession:
    """Open a transaction in the claimed conversation's original tenant."""
    return tenant_session(fence.tenant, maker=async_session)


def current_run_fence() -> RunFence | None:
    return _current.get()


@contextmanager
def run_fence_scope(fence: RunFence | None) -> Iterator[None]:
    token = _current.set(fence)
    try:
        yield
    finally:
        _current.reset(token)


def fence_for_run(run: ConversationRun) -> RunFence:
    from app.services.ag_ui_fork_branch import tracks_fork_branch

    if not (
        run.owner_token
        and run.worker_instance_id
        and run.owner_generation > 0
        and run.org_id
        and run.tenant_id
    ):
        raise RunOwnershipLost("Missing chat run ownership")
    return RunFence(
        run.id,
        run.worker_instance_id,
        run.owner_generation,
        run.owner_token,
        OrgContext(org_id=run.org_id, tenant_id=run.tenant_id, user_id=run.user_id),
        run.conversation_id,
        run.started_at,
        run.execution_contract_version,
        skill_policy_mode=(run.metadata_json or {}).get("skill_policy_mode", "legacy"),
        resume_parent=run.parent_run_id if run.source == "resume" else None,
        company_search=(run.metadata_json or {}).get("search_version") == 2,
        fork_source=run.source if tracks_fork_branch(run) else None,
        chat_resume=(
            run.execution_contract_version is not None
            and run.source == "resume"
            and run.parent_run_id is not None
            and bool(run.interrupt_id)
        ),
    )


def claim_run_owner(run: ConversationRun, worker_instance_id: str) -> RunFence:
    """Rotate the capability under the caller's locked, authorized run transaction."""
    if run.status != "running" or not run.is_active or not run.org_id or not run.tenant_id:
        raise RunOwnershipLost("Chat run cannot be claimed")
    run.owner_generation += 1
    run.owner_token = uuid.uuid4()
    run.worker_instance_id = worker_instance_id
    run.heartbeat_at = utc_now_naive()
    return fence_for_run(run)


def run_fence_statement(
    fence: RunFence, *, allow_canceling: bool = False, allow_terminal: bool = False
) -> Select[tuple[ConversationRun]]:
    statuses = ["running"]
    if allow_canceling:
        statuses.append("canceling")
    if allow_terminal:
        statuses.extend(RUN_TERMINAL_STATUSES)
    statement = (
        select(ConversationRun)
        .where(
            ConversationRun.id == fence.run_id,
            ConversationRun.conversation_id == fence.conversation_id,
            ConversationRun.tenant_id == fence.tenant.tenant_id,
            ConversationRun.org_id == fence.tenant.org_id,
            owned_run_predicate(fence.tenant),
            ConversationRun.worker_instance_id == fence.worker_instance_id,
            ConversationRun.owner_token == fence.owner_token,
            ConversationRun.owner_generation == fence.generation,
            ConversationRun.status.in_(statuses),
        )
        .options(noload(ConversationRun.metrics))
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if not allow_terminal:
        statement = statement.where(ConversationRun.is_active.is_(True))
    return statement


async def lock_run_fence(
    db: AsyncSession,
    fence: RunFence,
    *,
    allow_canceling: bool = False,
    allow_terminal: bool = False,
) -> ConversationRun:
    from app.authz.execution_lock_cursor import LockClass
    from app.authz.organization_execution_locks import lock_query

    statement = run_fence_statement(
        fence, allow_canceling=allow_canceling, allow_terminal=allow_terminal
    )
    row = (
        await lock_query(db, LockClass.RUN, statement)
        if fence.contract_version == 1
        else await db.scalar(statement)
    )
    if row is None:
        raise RunOwnershipLost("Chat run ownership has changed")
    return row


async def lock_current_output(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    run_id: str | uuid.UUID,
    allow_canceling: bool = False,
    allow_terminal: bool = False,
) -> ConversationRun | None:
    """Hold the publishing generation's row lock through its output transaction."""
    fence = current_run_fence()
    if fence is None:
        return None
    if str(fence.run_id) != str(run_id) or fence.conversation_id != conversation_id:
        raise RunOwnershipLost("Output belongs to another chat run")
    await authorize_boundary(db, fence, "publish")
    return await lock_run_fence(
        db, fence, allow_canceling=allow_canceling, allow_terminal=allow_terminal
    )


async def authorize_boundary(
    db: AsyncSession, fence: RunFence, action: str, *, participant_path: str | None = None
) -> None:
    if fence.contract_version is None:
        return
    from app.authz.execution_access import Pins, check_access
    from app.authz.execution_mode import available
    from app.models.execution_contract import Participant

    ctx = fence.tenant
    if fence.contract_version != 1 or (
        action != "publish" and not available(ctx.tenant_id, ctx.org_id)
    ):
        raise ExecutionPermissionChanged("Execution contract paused")
    from app.agent_runtime.delegated_child_control import active_child, current_child_actor

    child = active_child()
    if child and child.run_id != fence.run_id:
        raise ExecutionPermissionChanged("Child belongs to a different run")
    current = current_child_actor()
    agent_id = current.child_agent_id if current else None
    if participant_path and participant_path != "root":
        from app.agent_runtime.prepared_subagent_catalog import GENERAL_PURPOSE_NAME

        target = dict(fence.child_paths).get(participant_path)
        if not target and participant_path != f"root/{GENERAL_PURPOSE_NAME}":
            from app.team.split import check_dynamic_boundary

            await check_dynamic_boundary(db, fence, participant_path)
        agent_id = target
    pid = await db.scalar(
        select(Participant.participant_id).where(
            Participant.run_id == fence.run_id,
            Participant.tenant_id == ctx.tenant_id,
            Participant.org_id == ctx.org_id,
            Participant.actor_agent_id == agent_id
            if agent_id
            else Participant.parent_path_id.is_(None),
        )
    )
    if not pid:
        raise ExecutionPermissionChanged("Missing execution participant")
    if action in ("model", "send", "resume", "prepare", "child", "publish"):
        from app.team.context import require_current_context

        await require_current_context(
            db,
            fence,
            child=bool(
                action == "child" or child or (participant_path and participant_path != "root")
            ),
        )
    decision = await check_access(db, pid, action, Pins(ctx, fence.pins_for(agent_id)))
    if decision.code == "held":
        raise ExecutionAuthorityUnavailable("Execution authority temporarily unavailable")
    if not decision.allowed:
        raise ExecutionPermissionChanged("Execution permission changed")
