"""Fence writes and calls made by a recoverable chat execution generation."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, NamedTuple

from langgraph.errors import GraphBubbleUp
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import noload

from app.authz.conversation_run_scope import owned_run_predicate, private_run_predicate
from app.authz.execution_pins import CredentialPin
from app.authz.org_context import OrgContext
from app.database import async_session, tenant_session
from app.models.conversation_run import RUN_TERMINAL_STATUSES, ConversationRun, utc_now_naive

if TYPE_CHECKING:
    from app.agent_runtime.moldy_platform import Boundary
    from app.agent_runtime.runtime_config import AgentConfig

logger = logging.getLogger(__name__)

APPROVAL_STEP_KEY = "approval_step_v1"
"""Run metadata: a run split with team members asked on the ``GuardedApprovalMiddleware``
node, so the runs that carry the person's answer ask there too (``connection_guard_order``)."""


WITHDRAWN_KEY = "team_withdrawn_v1"
"""Run metadata: what the chat's team said that this run and the later ones leave out
(``app.team.withdrawn``)."""


class RunOwnershipLost(GraphBubbleUp, RuntimeError):
    """A worker can no longer act on behalf of this running generation."""


class ExecutionAuthorityUnavailable(RunOwnershipLost):
    """A fresh authorization decision could not be obtained."""


class ExecutionPermissionChanged(RunOwnershipLost):
    """The owner must stop and record a failure, subject to its original fence."""


class MainRetry(NamedTuple):
    input_id: str
    failed_input_id: str
    failed_run_id: str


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
    approval_step: bool = field(default=False, kw_only=True)
    resume_parent: uuid.UUID | None = None
    chat_resume: bool = False
    fork_source: str | None = None
    main_tool_owner: uuid.UUID | None = None
    main_proposals: bool = field(default=False, kw_only=True)
    main_view: uuid.UUID | None = field(default=None, kw_only=True)
    main_access: bool = field(default=False, kw_only=True)
    main_draft: str | None = field(default=None, kw_only=True)
    result_notice: str | None = None
    return_sources: tuple[str, ...] | None = None
    selection_input_id: str | None = field(default=None, kw_only=True)
    main_model_id: str | None = field(default=None, kw_only=True)
    main_output_limit: tuple[str, int] | None = field(default=None, kw_only=True)
    retry_origin: MainRetry | None = field(default=None, kw_only=True)
    turn_input_id: str | None = None
    reference_input_id: str | None = None
    turn_message_id: str | None = field(default=None, kw_only=True)
    withdrawn: frozenset[uuid.UUID] = field(default=frozenset(), kw_only=True)
    passed: set[tuple[str, uuid.UUID]] = field(
        default_factory=set, kw_only=True, compare=False, repr=False
    )
    """The messages of the team that went through these rules (``GatePolicy.version``) in this run,
    so that a text is not checked again for each model call."""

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
        from app.agent_runtime.runtime_config import OrganizationChatConfig
        from app.authz.execution_pins import credential_pins

        children = cfg.child_spend_models
        return replace(
            self,
            credentials=credential_pins(cfg),
            main_model_id=cfg.model_id if self.return_sources is not None else None,
            main_output_limit=(
                (cfg.model_name, cfg.main_output_limit)
                if self.return_sources is not None
                and cfg.model_id
                and isinstance(cfg, OrganizationChatConfig)
                and cfg.provider == "openai_compatible"
                and not cfg.model_fallback_chain
                and cfg.main_output_limit
                else None
            ),
            child_credentials=tuple(
                (child.agent_id, child.credentials) for child in children.values() if child.agent_id
            ),
            child_paths=tuple(
                (f"root/{name}", child.agent_id)
                for name, child in children.items()
                if child.agent_id
            ),
        )

    def matches_owner(self, run: ConversationRun) -> bool:
        persisted = replace(
            self,
            credentials=(),
            child_credentials=(),
            child_paths=(),
            main_model_id=None,
            main_output_limit=None,
        )
        return persisted == fence_for_run(run)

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


_unowned_view: ContextVar[RunFence | None] = ContextVar("unowned_main_view", default=None)


def _view_without_owner(run: ConversationRun) -> RunFence | None:
    from app.services.tool_request_plan import MAIN_VIEW

    metadata = run.metadata_json or {}
    if (
        metadata.get(MAIN_VIEW) is not True
        or run.run_source != "CHAT"
        or run.execution_contract_version is not None
        or run.owner_generation
        or run.org_id is None
        or run.tenant_id is None
    ):
        return None
    sources = metadata.get("moldy_return_sources")
    return RunFence(
        run.id,
        "",
        0,
        uuid.uuid4(),
        OrgContext(org_id=run.org_id, tenant_id=run.tenant_id, user_id=run.user_id),
        run.conversation_id,
        main_view=run.agent_id,
        main_access=True,
        return_sources=None if sources is None else tuple(sources),
    )


@contextmanager
def main_view_scope(run: ConversationRun, cfg: AgentConfig) -> Iterator[None]:
    """Let a run of the main chat that has no contract read the chat as its other runs do.

    What it reads with is no owner: its generation and token are no run's, so it can lock and
    write nothing."""
    from app.agent_runtime.moldy_platform import main_tools_scope
    from app.services.moldy_platform import read

    if (view := _view_without_owner(run)) is None:
        yield
        return
    view = view.with_config(cfg)
    token = _unowned_view.set(view)
    try:
        with main_tools_scope(view, read):
            yield
    finally:
        _unowned_view.reset(token)


def current_main_view() -> RunFence | None:
    """The current owner, or what a run without one reads the main chat with."""
    return current_run_fence() or _unowned_view.get()


def withdrawn_by(metadata: Mapping[str, Any] | None) -> frozenset[uuid.UUID]:
    mark = (metadata or {}).get(WITHDRAWN_KEY) or {}
    return frozenset(uuid.UUID(item) for item in mark.get("items", ()))


def fence_for_run(run: ConversationRun) -> RunFence:
    from app.services.ag_ui_fork_branch import tracks_fork_branch
    from app.services.moldy_access_run import draft_mode

    if not (
        run.owner_token
        and run.worker_instance_id
        and run.owner_generation > 0
        and run.org_id
        and run.tenant_id
    ):
        raise RunOwnershipLost("Missing chat run ownership")
    metadata = run.metadata_json or {}
    current = metadata.get("queue_input_id")
    origin = metadata.get("moldy_retry_origin")
    return RunFence(
        run.id,
        run.worker_instance_id,
        run.owner_generation,
        run.owner_token,
        OrgContext(org_id=run.org_id, tenant_id=run.tenant_id, user_id=run.user_id),
        run.conversation_id,
        run.started_at,
        run.execution_contract_version,
        reference_input_id=((run.metadata_json or {}).get("moldy_turn_references") or {}).get(
            "input_id"
        ),
        turn_input_id=(run.metadata_json or {}).get("moldy_selection_input")
        if (run.metadata_json or {}).get("moldy_turn_instructions")
        else None,
        turn_message_id=metadata.get("moldy_fork_question"),
        withdrawn=withdrawn_by(metadata),
        selection_input_id=(run.metadata_json or {}).get("moldy_selection_input"),
        retry_origin=MainRetry(current, origin[0], origin[1])
        if isinstance(origin, list)
        and isinstance(current, str)
        and len(origin) == 2
        and all(isinstance(item, str) for item in origin)
        else None,
        return_sources=tuple((run.metadata_json or {})["moldy_return_sources"])
        if "moldy_return_sources" in (run.metadata_json or {})
        else None,
        result_notice=(run.metadata_json or {}).get("moldy_result_notice"),
        main_draft=draft_mode(run),
        main_access=("moldy_access_v1" in metadata or "moldy_platform_read" in metadata)
        and (not metadata.get("moldy_result_notice") or metadata.get("moldy_main_view_v1") is True)
        and run.run_source == "CHAT",
        main_proposals=(run.metadata_json or {}).get("moldy_proposals_v1") is True
        and run.source == "chat",
        main_tool_owner=(
            run.agent_id
            if (run.metadata_json or {}).get("moldy_main_tools_v1") is True
            and (run.metadata_json or {}).get("moldy_platform_read")
            and not (run.metadata_json or {}).get("inbox_source")
            and not (run.metadata_json or {}).get("moldy_result_notice")
            and run.run_source == "CHAT"
            and run.source in ("chat", "resume", "edit", "regenerate")
            and run.execution_contract_version == 1
            else None
        ),
        main_view=(
            run.agent_id
            if metadata.get("moldy_main_view_v1") is True
            and run.run_source == "CHAT"
            and run.execution_contract_version in (None, 1)
            else None
        ),
        skill_policy_mode=(run.metadata_json or {}).get("skill_policy_mode", "legacy"),
        approval_step=run.source == "resume" and metadata.get(APPROVAL_STEP_KEY) is True,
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
    if fence.result_notice is not None:
        from app.authz.conversation_input_scope import owned_input_predicate
        from app.exceptions import AppError
        from app.models.conversation_run_input import ConversationRunInput
        from app.services.moldy_results import verify_admission

        if (
            fence.contract_version != 1
            or action not in {"model", "publish"}
            or participant_path not in (None, "root")
        ):
            raise ExecutionPermissionChanged("Result turns are read-only")
        delivered = (
            select(ConversationRun.id).where(
                ConversationRun.conversation_id == fence.conversation_id,
                ConversationRun.metadata_json["moldy_result_notice"].as_string()
                == fence.result_notice,
            )
            if fence.resume_parent
            else [fence.run_id]
        )
        item = await db.scalar(
            select(ConversationRunInput)
            .where(
                owned_input_predicate(fence.tenant),
                ConversationRunInput.conversation_id == fence.conversation_id,
                ConversationRunInput.run_id.in_(delivered),
                ConversationRunInput.id == uuid.UUID(fence.result_notice),
                ConversationRunInput.status == "claimed",
                ConversationRunInput.execution_request_id.is_not(None),
            )
            .execution_options(populate_existing=True)
        )
        if item is None:
            raise ExecutionPermissionChanged("Result delivery no longer active")
        try:
            await verify_admission(db, fence.tenant, item)
        except AppError as exc:
            if exc.status >= 500:
                raise ExecutionAuthorityUnavailable(
                    "Result authority temporarily unavailable"
                ) from exc
            raise ExecutionPermissionChanged("Result access changed") from exc
    if fence.return_sources is not None:
        from app.services.returned_turns import returned_turns

        scope = await returned_turns(db, fence.tenant, fence.conversation_id)
        if (
            fence.run_id in scope.denied
            or tuple(scope.readable(fence.run_id)) != fence.return_sources
        ):
            raise ExecutionPermissionChanged("Result access changed")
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


async def _recheck_selection(db: AsyncSession, fence: RunFence) -> None:
    if fence.selection_input_id is None or fence.turn_input_id is not None:
        return
    from fastapi import HTTPException

    from app.agent_runtime.moldy_platform import ReadRequest
    from app.exceptions import AppError
    from app.services.moldy_platform import read

    run = await lock_run_fence(db, fence)
    if (run.metadata_json or {}).get("moldy_selection_input") != fence.selection_input_id:
        raise ExecutionPermissionChanged("Selection changed")
    try:
        result = await read(db, run, ReadRequest(kind="selected"))
    except (AppError, HTTPException) as exc:
        status = exc.status if isinstance(exc, AppError) else exc.status_code
        if status >= 500:
            raise ExecutionAuthorityUnavailable("Selection check unavailable") from exc
        raise ExecutionPermissionChanged("Selection changed") from exc
    except ValueError as exc:
        raise ExecutionPermissionChanged("Invalid selection") from exc
    if not result.get("items"):
        raise ExecutionPermissionChanged("Selection unavailable")


async def _fork_point(db: AsyncSession, fence: RunFence) -> str | None:
    """Where this edit or regeneration left the chat, which selects its branch once it ends."""
    from app.authz.scoping import private_scope_predicate
    from app.models.ag_ui_command_receipt import AgUiCommandReceipt

    return await db.scalar(
        select(AgUiCommandReceipt.checkpoint_id).where(
            AgUiCommandReceipt.run_id == fence.run_id,
            AgUiCommandReceipt.conversation_id == fence.conversation_id,
            private_scope_predicate(AgUiCommandReceipt, fence.tenant),
        )
    )


async def visible_main_messages(fence: RunFence) -> frozenset[str] | None:
    """Use committed branch ownership to discard withdrawn turns before selecting context."""
    from langchain_core.messages import HumanMessage

    from app.agent_runtime.own_history import own_history
    from app.authz.conversation_scope import require_private_conversation
    from app.services.ag_ui_snapshot_history import load_snapshot_history
    from app.services.returned_turns import returned_turns

    ctx, cid = fence.tenant, fence.conversation_id
    async with open_run_session(fence) as db:
        if fence.return_sources is not None:
            from fastapi import HTTPException

            from app.exceptions import AppError
            from app.services.moldy_models import check_running_model

            try:
                await check_running_model(db, ctx, cid, fence.main_model_id)
            except (AppError, HTTPException) as exc:
                status = exc.status if isinstance(exc, AppError) else exc.status_code
                if status >= 500:
                    raise ExecutionAuthorityUnavailable("Model check unavailable") from exc
                raise ExecutionPermissionChanged("Model access changed") from exc
        scope = await returned_turns(db, ctx, cid)
        if (
            fence.return_sources is not None
            and tuple(scope.readable(fence.run_id)) != fence.return_sources
        ):
            raise ExecutionPermissionChanged("Task result permission changed")
        if not scope.denied:
            await _recheck_selection(db, fence)
            return None
        if fence.run_id in scope.denied - scope.questions:
            raise ExecutionPermissionChanged("Task result permission changed")
        conversation = await require_private_conversation(db, cid, ctx)
        branch = conversation.active_branch_checkpoint_id
        fork_point = await _fork_point(db, fence) if fence.fork_source else None
        with own_history():
            history = await load_snapshot_history(
                db, conversation, ctx, fork_point=fork_point, without=fence.withdrawn
            )
        visible: set[str] = set()
        tainted = False
        for ref in history.messages:
            owner = history.checkpoint_run_ids.get(ref.checkpoint_id or "")
            message = ref.message
            if owner is None:
                tainted = True
                continue
            if tainted and owner != fence.run_id:
                continue
            if owner in scope.denied and not (
                owner == fence.run_id
                and owner in scope.questions
                and isinstance(message, HumanMessage)
                and not message.name
            ):
                continue
            mid = message.get("id") if isinstance(message, dict) else message.id
            if isinstance(mid, str) and mid:
                visible.add(mid)
        current = await require_private_conversation(db, cid, ctx)
        if current.active_branch_checkpoint_id != branch or scope != await returned_turns(
            db, ctx, cid
        ):
            raise ExecutionPermissionChanged("Conversation changed during restoration")
        await _recheck_selection(db, fence)
        return frozenset(visible)


async def main_read_only(
    db: AsyncSession, fence: RunFence, run: ConversationRun, *, lock: bool = False
) -> bool:
    from app.services.moldy_access_run import live

    if run.id != fence.run_id or run.conversation_id != fence.conversation_id:
        raise ExecutionPermissionChanged("Conversation changed during execution")
    return (await live(db, fence.tenant, run, lock=lock)).mode == "read_only"


async def view_read_only(view: RunFence) -> bool:
    """``main_read_only`` for a run that nobody asked for. What cannot be told is read-only."""
    try:
        async with open_run_session(view) as db:
            run = await db.scalar(
                select(ConversationRun).where(
                    private_run_predicate(view.tenant), ConversationRun.id == view.run_id
                )
            )
            return run is None or await main_read_only(db, view, run)
    except Exception:
        logger.warning("main chat access cannot be told run_id=%s", view.run_id, exc_info=True)
        return True


async def current_instructions(fence: RunFence) -> list[str]:
    from app.exceptions import AppError
    from app.services.execution_contract.identity import ContractError
    from app.services.moldy_turn_skills import instructions

    async with open_run_session(fence) as db:
        try:
            return await instructions(db, fence)
        except (AppError, ContractError, UnicodeError) as exc:
            raise ExecutionPermissionChanged("Selected instructions are unavailable") from exc


async def current_references(fence: RunFence) -> str:
    from fastapi import HTTPException

    from app.exceptions import AppError
    from app.services.chat_resource_context_errors import ResourceContextNotFoundError
    from app.services.execution_contract.identity import ContractError
    from app.services.moldy_turn_references import references

    async with open_run_session(fence) as db:
        try:
            return await references(db, fence)
        except (
            AppError,
            ContractError,
            HTTPException,
            ResourceContextNotFoundError,
            ValueError,
        ) as exc:
            raise ExecutionPermissionChanged("Selected references are unavailable") from exc


async def boundary_recorded(fence: RunFence, boundary: Boundary) -> bool:
    from app.exceptions import AppError
    from app.services.moldy_history import recorded

    async with open_run_session(fence) as db:
        try:
            return await recorded(db, fence.tenant, fence.conversation_id, boundary)
        except AppError:
            return False


async def earlier_materials(
    fence: RunFence, questions: Collection[str]
) -> dict[str, tuple[list[str], str]]:
    """Skills and references that these questions were sent with. The run is locked last.

    Reading them again takes a request of the person's own."""
    from fastapi import HTTPException

    from app.exceptions import AppError
    from app.services import moldy_turn_references, moldy_turn_skills
    from app.services.execution_contract.identity import ContractError
    from app.skills.execution import execution_plans

    if (
        not questions
        or fence.contract_version != 1
        or not (fence.main_tool_owner or fence.main_view)
    ):
        return {}
    async with open_run_session(fence) as db:
        try:
            turns = await moldy_turn_skills.earlier_turns(db, fence, questions)
            skills = await moldy_turn_skills.earlier(db, fence, turns)
            references = await moldy_turn_references.earlier(db, fence, turns)
            if skills or references:
                await execution_plans.authorize(db, fence, "read")
        except (AppError, HTTPException) as exc:
            raise ExecutionAuthorityUnavailable("Earlier materials unavailable") from exc
        except ContractError as exc:
            raise ExecutionPermissionChanged("Earlier materials are not readable") from exc
    return {key: (skills.get(key, []), references.get(key, "")) for key in {*skills, *references}}
