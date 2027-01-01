"""Conversation run service compatibility facade (Task 10 I4 split).

``create_run`` and the run state machine live in ``conversation_run_creation``;
terminal-output and stale-sweep persistence live in ``conversation_run_creation_persistence``.
Both are re-exported here unchanged; read queries stay here.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import Exists

from app.agent_runtime import event_names
from app.agent_runtime.ag_ui_v1_usage import model_usage_label
from app.agent_runtime.runtime_policy import RuntimePolicySnapshotError
from app.authz.company_catalog import model_scope
from app.authz.conversation_run_scope import (
    RunConversationTarget,
    lock_run_conversation,
    private_run_predicate,
    resume_parent_predicate,
    settled_chat_charge_predicate,
)
from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_query
from app.authz.private_actor import require_private_actor
from app.config import settings
from app.exceptions import ConflictError
from app.models.conversation import INDEPENDENT_JOB_SOURCE, Conversation
from app.models.conversation_run import (
    RUN_ACTIVE_STATUSES,
    RUN_OPERATIONS,
    RUN_TERMINAL_STATUSES,
    ConversationRun,
)
from app.models.conversation_run_input import ConversationRunInput
from app.models.model import Model
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from app.schemas.conversation_scope import ConversationPolicyTarget
from app.services import trace_storage
from app.services.artifact_service import finalize_artifacts_for_run
from app.services.conversation_audit_service import record_conversation_run_audit
from app.services.conversation_run_creation import (
    ALLOWED_TRANSITIONS,
    RunSource,
    RunStatus,
    _conflict,
    _is_active_run_unique_violation,
    create_run,
    utc_now_naive,
)
from app.services.conversation_run_creation_persistence import (
    _pause_uncertain_owned_run_queues,
    finalize_run_outputs_for_status,
    mark_stale_active_runs,
    sweep_stale_conversation_runs,
)
from app.services.conversation_run_envelope_projection import project_owned_envelopes
from app.services.conversation_run_state import heartbeat_run, request_cancel_run, transition_run
from app.services.conversation_runtime_policy import (
    copy_snapshot_to_run,
    ensure_conversation_runtime_policy,
    require_parent_snapshot_match,
)
from app.services.returned_turns import UNSHOWN_WAIT

logger = logging.getLogger(__name__)


def _resume_exists(readable_run_ids: set[uuid.UUID] | None) -> Exists:
    resume = aliased(ConversationRun)
    successor = select(resume.id).where(resume_parent_predicate(resume), resume.source == "resume")
    if readable_run_ids is not None:
        successor = successor.where(resume.id.in_(readable_run_ids))
    return successor.exists()


def unresolved_interrupt(readable_run_ids: set[uuid.UUID] | None) -> ColumnElement[bool]:
    """``end_unshown_wait`` leaves its error on a run that waits for nobody any more."""
    return (
        (ConversationRun.status == "interrupted")
        & ConversationRun.error_code.is_distinct_from(UNSHOWN_WAIT)
        & ~_resume_exists(readable_run_ids)
    )


async def _latest_interrupted_run(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    context: OrgContext,
    readable_run_ids: set[uuid.UUID] | None = None,
) -> ConversationRun | None:
    query = select(ConversationRun).where(
        ConversationRun.conversation_id == conversation_id,
        private_run_predicate(context),
        unresolved_interrupt(readable_run_ids),
    )
    if readable_run_ids is not None:
        query = query.where(ConversationRun.id.in_(readable_run_ids))
    return await db.scalar(
        query.order_by(
            ConversationRun.completed_at.desc(), ConversationRun.created_at.desc()
        ).limit(1)
    )


async def get_latest_interrupted_run(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    context: OrgContext,
    readable_run_ids: set[uuid.UUID] | None = None,
) -> ConversationRun | None:
    await require_private_actor(db, context)
    return await _latest_interrupted_run(
        db,
        conversation_id=conversation_id,
        context=context,
        readable_run_ids=readable_run_ids,
    )


async def resume_candidate_status(
    db: AsyncSession,
    conversation: Conversation,
    context: OrgContext,
    *,
    run_id: uuid.UUID | None = None,
) -> tuple[uuid.UUID, str] | None:
    """Observe only the owned run identity and state while its worker can still be writing."""
    await require_private_actor(db, context)
    readable_ids = await readable_conversation_run_ids(db, conversation, context)
    query = select(ConversationRun.id, ConversationRun.status).where(
        ConversationRun.conversation_id == conversation.id,
        private_run_predicate(context),
        or_(
            ConversationRun.is_active.is_(True),
            unresolved_interrupt(readable_ids),
        ),
    )
    if readable_ids is not None:
        query = query.where(ConversationRun.id.in_(readable_ids))
    if run_id is not None:
        query = query.where(ConversationRun.id == run_id)
    candidate = (
        await db.execute(
            query.order_by(
                ConversationRun.is_active.asc(),
                ConversationRun.completed_at.desc(),
                ConversationRun.created_at.desc(),
            ).limit(1)
        )
    ).one_or_none()
    return (candidate.id, candidate.status) if candidate else None


async def get_active_run(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    context: OrgContext,
) -> ConversationRun | None:
    await require_private_actor(db, context)
    result = await db.execute(
        select(ConversationRun).where(
            ConversationRun.conversation_id == conversation_id,
            private_run_predicate(context),
            ConversationRun.is_active.is_(True),
        )
    )
    return result.scalar_one_or_none()


async def readable_conversation_run_ids(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> set[uuid.UUID] | None:
    """Independent job reads are limited to their run lineage; ordinary chats use their scope."""
    if conversation.source != INDEPENDENT_JOB_SOURCE:
        return None
    from app.services.independent_job_runs import readable_independent_child_run_ids

    return await readable_independent_child_run_ids(
        db, conversation_id=conversation.id, context=context
    )


async def active_runs_for_conversations(
    db: AsyncSession,
    conversation_ids: Sequence[uuid.UUID],
    context: OrgContext,
    *,
    readable_run_ids: set[uuid.UUID] | None = None,
) -> dict[uuid.UUID, ConversationRun]:
    await require_private_actor(db, context)
    if not conversation_ids:
        return {}
    query = (
        select(ConversationRun)
        .where(
            ConversationRun.conversation_id.in_(conversation_ids),
            private_run_predicate(context),
            or_(
                ConversationRun.is_active.is_(True),
                unresolved_interrupt(readable_run_ids),
            ),
        )
        .order_by(
            ConversationRun.conversation_id,
            ConversationRun.is_active.desc(),
            ConversationRun.created_at.desc(),
        )
    )
    if readable_run_ids is not None:
        query = query.where(ConversationRun.id.in_(readable_run_ids))
    result = await db.execute(query)
    runs: dict[uuid.UUID, ConversationRun] = {}
    for run in result.scalars().all():
        runs.setdefault(run.conversation_id, run)
    return runs


async def current_run_for_conversation(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    context: OrgContext,
    readable_run_ids: set[uuid.UUID] | None = None,
) -> ConversationRun | None:
    rows = await active_runs_for_conversations(
        db, [conversation_id], context, readable_run_ids=readable_run_ids
    )
    return rows.get(conversation_id)


async def latest_run_for_conversation(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    context: OrgContext,
    readable_run_ids: set[uuid.UUID] | None = None,
    until: datetime | None = None,
) -> ConversationRun | None:
    """최신 run을 상태와 무관하게 1건 반환.

    ``active_run`` 은 active/미해결 interrupted 만 보고하므로 canceled 처럼
    terminal 로 끝난 마지막 turn 의 상태를 알 수 없다. 메시지는 checkpointer
    파생이라 run_id(uuid4) ↔ message id(uuid5) 매칭이 불가능해, "마지막 turn
    이 취소되었다" 는 사실은 conversation 단위 최신 run 으로만 durable 하게
    전달할 수 있다 (``ix_conversation_runs_conversation_created`` 인덱스 사용).
    """
    await require_private_actor(db, context)
    query = select(ConversationRun).where(
        ConversationRun.conversation_id == conversation_id, private_run_predicate(context)
    )
    if readable_run_ids is not None:
        query = query.where(ConversationRun.id.in_(readable_run_ids))
    if until is not None:
        query = query.where(ConversationRun.created_at <= until)
    return await db.scalar(query.order_by(ConversationRun.created_at.desc()).limit(1))


async def get_run_for_user(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    context: OrgContext,
    for_update: bool = False,
) -> ConversationRun | None:
    """``for_update=True`` 는 이후 ``transition_run`` 으로 상태를 바꿀 호출자용.

    Postgres 에서 row lock 으로 worker/heartbeat 와의 read-modify-write 경합을
    직렬화한다 (SQLite dialect 는 FOR UPDATE 를 무시 — 테스트는 단일 루프라 안전).
    """
    await require_private_actor(db, context)
    stmt = select(ConversationRun).where(
        ConversationRun.id == run_id,
        ConversationRun.conversation_id == conversation_id,
        private_run_predicate(context),
    )
    if for_update:
        return await lock_query(db, LockClass.RUN, stmt.with_for_update())
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def used_chat_model(
    db: AsyncSession, run: ConversationRun, conversation: Conversation
) -> str | None:
    if conversation.source != "ui" or run.source not in RUN_OPERATIONS:
        return None
    charged_model = (
        select(Model.model_name)
        .select_from(SpendEvent)
        .join(Model, Model.id == SpendEvent.model_id)
        .where(
            settled_chat_charge_predicate(conversation),
            SpendEvent.usage_id == TokenUsage.id,
            SpendEvent.purpose.in_(("chat", "chat_refusal_retry")),
            model_scope(conversation.tenant_id),
        )
        .order_by(SpendEvent.created_at.desc(), SpendEvent.event_id.desc())
        .limit(1)
        .correlate(TokenUsage)
        .scalar_subquery()
    )
    name = await db.scalar(
        select(func.coalesce(charged_model, TokenUsage.model_name)).where(
            TokenUsage.run_id == run.id,
            TokenUsage.conversation_id == conversation.id,
            TokenUsage.tenant_id == conversation.tenant_id,
            TokenUsage.org_id == conversation.org_id,
            TokenUsage.caller_user_id == conversation.user_id,
            TokenUsage.agent_id == conversation.agent_id,
        )
    )
    return model_usage_label(name) if name != "unknown" else None


__all__ = [
    "used_chat_model",
    "ALLOWED_TRANSITIONS",
    "RUN_ACTIVE_STATUSES",
    "RUN_TERMINAL_STATUSES",
    "active_runs_for_conversations",
    "create_run",
    "current_run_for_conversation",
    "finalize_run_outputs_for_status",
    "get_active_run",
    "get_latest_interrupted_run",
    "unresolved_interrupt",
    "get_run_for_user",
    "heartbeat_run",
    "latest_run_for_conversation",
    "mark_stale_active_runs",
    "request_cancel_run",
    "sweep_stale_conversation_runs",
    "transition_run",
]
__all__ += ["HTTPException", "IntegrityError", "AsyncSession", "aliased", "event_names"]
__all__ += ["RuntimePolicySnapshotError", "RunConversationTarget", "lock_run_conversation"]
__all__ += ["private_run_predicate", "resume_parent_predicate", "OrgContext", "settings"]
__all__ += ["require_private_actor", "ConflictError", "Conversation", "ConversationRun"]
__all__ += ["ConversationRunInput", "ConversationPolicyTarget", "trace_storage", "func", "or_"]
__all__ += ["finalize_artifacts_for_run", "record_conversation_run_audit", "select"]
__all__ += ["_conflict", "_is_active_run_unique_violation", "RunSource", "RunStatus"]
__all__ += ["_pause_uncertain_owned_run_queues", "utc_now_naive", "project_owned_envelopes"]
__all__ += ["copy_snapshot_to_run", "ensure_conversation_runtime_policy"]
__all__ += ["require_parent_snapshot_match"]
