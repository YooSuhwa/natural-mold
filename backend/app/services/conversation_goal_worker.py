"""Bind ordinary chat attempts and dispatch durable, restricted goal continuations."""

from __future__ import annotations

import json
import logging
from functools import partial
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.agent_runtime.runtime.goal_run import goal_setup_allowed
from app.agent_runtime.runtime_config import AgentConfig
from app.approvals.emergency import refuse_run
from app.authz.conversation_agent_checks import queue_dispatch_denial
from app.authz.conversation_input_scope import owned_input_predicate
from app.authz.conversation_scope import resolve_conversation_actor
from app.authz.dispatch_block import TRANSIENT, block_reason
from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_many
from app.authz.organization_execution_proof import live_proof
from app.authz.scoping import private_scope_predicate, same_private_scope
from app.authz.worker_conversation_scope import goal_reservation_owner_predicate
from app.config import settings
from app.database import SessionTenant
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_goal import ConversationGoal, GoalAttempt
from app.models.conversation_run import RUN_TERMINAL_STATUSES, ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.services.conversation_goal_service import (
    block_goal,
    block_goal_followup,
    capture_goal_attempt,
    evaluate_goal_attempt,
    goal_enabled,
    ordinary_conversation,
    pause_goal_for_history_change,
    verify_goal_followup,
)
from app.services.conversation_run_queue_mutations import require_queue_executable
from app.tenancy.limits import Subject, UsageLimits

logger = logging.getLogger(__name__)
GOAL_INPUT_SOURCE = "goal_followup"
ATTEMPT_KEY = "goal_attempt_id"
INPUT_KEY = "goal_followup_input_id"
GOAL_CONTINUE = (
    "대화 목표를 이어서 진행하세요. 이번 차례에는 읽기와 이 대화의 파일 저장만 할 수 있습니다."
)


def _goal_context(goal: ConversationGoal) -> str:
    return json.dumps(
        {"goal": goal.title, "version": goal.version, "completion_criteria": goal.criteria},
        ensure_ascii=False,
    )


async def capture_new_run(
    db: AsyncSession,
    *,
    conversation: Conversation,
    run: ConversationRun,
    interrupted_parent: ConversationRun | None,
) -> None:
    """Only the server may stamp the attempt and the restricted followup identity."""
    metadata = dict(run.metadata_json or {})
    for key in (ATTEMPT_KEY, INPUT_KEY):
        metadata.pop(key, None)
    if interrupted_parent is not None:
        parent_input = (interrupted_parent.metadata_json or {}).get(INPUT_KEY)
        if parent_input:
            metadata[INPUT_KEY] = parent_input
    if (
        run.run_source == "CHAT"
        and run.invoker_type == "user"
        and ordinary_conversation(conversation)
    ):
        if run.source in {"edit", "regenerate"}:
            await pause_goal_for_history_change(db, conversation)
        elif run.source in {"chat", "start", "resume"} and await goal_enabled(db, conversation):
            attempt = await capture_goal_attempt(db, conversation=conversation, run=run)
            if attempt is not None:
                metadata[ATTEMPT_KEY] = str(attempt.id)
                if run.source != "resume":
                    await _supersede_older_queue_items(
                        db, conversation, metadata.get("queue_input_id")
                    )
    if metadata != (run.metadata_json or {}):
        run.metadata_json = metadata or None


async def _supersede_older_queue_items(
    db: AsyncSession, conversation: Conversation, claiming_id: str | None
) -> None:
    query = select(ConversationRunInput.id).where(
        ConversationRunInput.conversation_id == conversation.id,
        owned_input_predicate(conversation),
        ConversationRunInput.source == GOAL_INPUT_SOURCE,
        ConversationRunInput.status == "pending",
    )
    if claiming_id is not None:
        query = query.where(ConversationRunInput.id != UUID(claiming_id))
    ids = list(await db.scalars(query))
    if ids:
        await db.execute(
            update(GoalAttempt)
            .where(
                GoalAttempt.followup_input_id.in_(ids), GoalAttempt.status == "followup_reserved"
            )
            .values(status="superseded")
        )
        await db.execute(
            update(ConversationRunInput)
            .where(ConversationRunInput.id.in_(ids))
            .values(status="canceled", revision=ConversationRunInput.revision + 1)
        )


async def configure_goal_runtime(db: AsyncSession, run: ConversationRun, cfg: AgentConfig) -> None:
    if cfg.room_execution is not None:
        cfg.goal_followup = False
        cfg.goal_context = None
        cfg.goal_placed = ()
        return
    metadata = run.metadata_json or {}
    cfg.goal_followup = bool(metadata.get(INPUT_KEY))
    cfg.goal_context = None
    cfg.goal_placed = ()
    attempt = metadata.get(ATTEMPT_KEY)
    told = await _told_goals(db, run, cfg.org_context)
    if not (attempt or told) or not await goal_enabled(db, cfg.org_context):
        return
    cfg.goal_placed = told
    if not attempt:
        return
    goal = await db.scalar(
        select(ConversationGoal)
        .join(GoalAttempt, GoalAttempt.goal_id == ConversationGoal.id)
        .where(
            GoalAttempt.id == UUID(attempt),
            GoalAttempt.run_id == run.id,
            GoalAttempt.goal_version == ConversationGoal.version,
            ConversationGoal.conversation_id == run.conversation_id,
            private_scope_predicate(ConversationGoal, cfg.org_context),
            ConversationGoal.status == "active",
        )
    )
    if goal is not None:
        cfg.goal_context = _goal_context(goal)
        cfg.goal_keep_question = partial(
            keep_goal_question, cfg.org_context, UUID(attempt), cfg.goal_context
        )


async def works_toward_goal(db: AsyncSession, run: ConversationRun) -> bool:
    """A run that goes on after an answer still does, even if the goal ended or changed while
    it waited."""
    while not {ATTEMPT_KEY, INPUT_KEY} & (run.metadata_json or {}).keys():
        if run.source != "resume" or not run.parent_run_id:
            return False
        run = await db.get_one(ConversationRun, run.parent_run_id)
    return True


async def _told_goals(
    db: AsyncSession, run: ConversationRun, context: OrgContext
) -> tuple[tuple[str, str], ...]:
    """Every wording this chat was given with its question. A goal that ended or waits stays
    where it was told; only an active one is told again after it changed."""
    rows = await db.execute(
        select(GoalAttempt.question_message_id, GoalAttempt.goal_text)
        .join(ConversationGoal, ConversationGoal.id == GoalAttempt.goal_id)
        .where(
            ConversationGoal.conversation_id == run.conversation_id,
            private_scope_predicate(ConversationGoal, context),
            GoalAttempt.question_message_id.is_not(None),
        )
        .order_by(GoalAttempt.created_at, GoalAttempt.id)
    )
    return tuple((question, text) for question, text in rows if question and text)


async def keep_goal_question(
    context: OrgContext, attempt_id: UUID, text: str, question_id: str
) -> None:
    """Record the question that ``text`` was first sent with: editing the goal loses its words."""
    from app import database

    async with database.tenant_session(context, maker=database.async_session) as db:
        await db.execute(
            update(GoalAttempt)
            .where(
                GoalAttempt.id == attempt_id,
                GoalAttempt.question_message_id.is_(None),
                GoalAttempt.goal_id.in_(
                    select(ConversationGoal.id).where(
                        private_scope_predicate(ConversationGoal, context)
                    )
                ),
            )
            .values(question_message_id=question_id, goal_text=text)
            .execution_options(synchronize_session=False)
        )
        await db.commit()


async def enqueue_reserved_followup(
    db: AsyncSession, conversation: Conversation, goal: ConversationGoal, attempt: GoalAttempt
) -> None:
    """The conversation lock serializes the decision, queue insert and receipt in one commit."""
    if attempt.followup_input_id is not None or attempt.followup_ordinal is None:
        return
    last_position = await db.scalar(
        select(func.max(ConversationRunInput.position)).where(
            ConversationRunInput.conversation_id == conversation.id
        )
    )
    queued = ConversationRunInput(
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        user_id=conversation.user_id,
        client_request_id=str(uuid4()),
        status="pending",
        source=GOAL_INPUT_SOURCE,
        position=(last_position or 0) + 1,
        priority=-1,
        revision=1,
        input_payload={"messages": [{"role": "user", "content": GOAL_CONTINUE}]},
        attachment_ids=[],
    )
    db.add(queued)
    await db.flush()
    attempt.followup_input_id = queued.id


async def reconcile_goal_run(db: AsyncSession, run_id: UUID, conversation_id: UUID) -> None:
    conversation = await db.scalar(select(Conversation).where(Conversation.id == conversation_id))
    if conversation is None:
        return
    run = await db.scalar(
        select(ConversationRun).where(
            ConversationRun.id == run_id,
            ConversationRun.conversation_id == conversation.id,
            same_private_scope(ConversationRun, conversation),
            ConversationRun.status.in_(RUN_TERMINAL_STATUSES),
        )
    )
    if run is None or not (run.metadata_json or {}).get(ATTEMPT_KEY):
        return
    try:
        context = await resolve_conversation_actor(db, conversation_id, conversation.user_id)
        agent_id = await require_queue_executable(db, conversation_id, context)
        denial = await queue_dispatch_denial(context, agent_id)
        if denial is not None:
            raise denial
    except (AppError, HTTPException) as exc:
        if block_reason(exc) in TRANSIENT or getattr(exc, "status", 0) >= 500:
            raise
        await db.scalar(
            select(Conversation.id).where(Conversation.id == conversation_id).with_for_update()
        )
        result = (
            await db.execute(
                select(ConversationGoal, GoalAttempt)
                .join(GoalAttempt, GoalAttempt.goal_id == ConversationGoal.id)
                .where(
                    GoalAttempt.run_id == run.id,
                    GoalAttempt.status == "pending",
                    ConversationGoal.conversation_id == conversation_id,
                )
                .with_for_update()
            )
        ).one_or_none()
        if result:
            goal, attempt = result
            attempt.status = "blocked"
            if goal.version == attempt.goal_version and goal.status == "active":
                await block_goal(db, goal, "permission_revoked", attempt=attempt)
        return
    evaluated = await evaluate_goal_attempt(db, conversation=conversation, run=run, context=context)
    if evaluated is not None:
        goal, attempt = evaluated
        if attempt.status == "followup_reserved":
            await enqueue_reserved_followup(db, conversation, goal, attempt)


async def reconcile_committed_goal(
    run_id: UUID, conversation_id: UUID, scope: SessionTenant | OrgContext
) -> None:
    from app.services.conversation_run_queue_launch import facade_attr

    async with facade_attr("_company_session")(scope) as db:
        await reconcile_goal_run(db, run_id, conversation_id)
        await db.commit()


async def recover_goal_attempts() -> None:
    """Rediscover terminal commits whose worker died before recording the goal decision."""
    if not settings.conversation_goals_enabled:
        return
    from app.services.conversation_run_queue_launch import facade_attr

    async with facade_attr("_session_factory")()() as db:
        rows = (
            await db.execute(
                select(
                    ConversationRun.id,
                    Conversation.id,
                    Conversation.tenant_id,
                    Conversation.user_id,
                )
                .select_from(GoalAttempt)
                .join(ConversationRun, ConversationRun.id == GoalAttempt.run_id)
                .join(Conversation, Conversation.id == ConversationRun.conversation_id)
                .where(
                    ConversationRun.status.in_(RUN_TERMINAL_STATUSES),
                    or_(
                        GoalAttempt.status == "pending",
                        (GoalAttempt.status == "followup_reserved")
                        & GoalAttempt.followup_input_id.is_(None),
                    ),
                )
                .order_by(ConversationRun.completed_at, ConversationRun.id)
                .limit(100)
            )
        ).all()
    for run_id, conversation_id, tenant_id, user_id in rows:
        try:
            await reconcile_committed_goal(
                run_id, conversation_id, SessionTenant(tenant_id, user_id)
            )
        except Exception:
            logger.exception("goal reconciliation will be retried run_id=%s", run_id)


async def allow_automatic_start(
    db: AsyncSession, *, conversation: Conversation, input_id: UUID, context: OrgContext
) -> bool:
    if not await verify_goal_followup(db, conversation=conversation, input_id=input_id):
        return False
    from app.services.conversation_goal_interrupts import waiting_goal_input_reason

    if reason := await waiting_goal_input_reason(
        db, conversation_id=conversation.id, context=context
    ):
        await block_goal_followup(db, conversation=conversation, input_id=input_id, reason=reason)
        return False
    if conversation.queue_paused:
        await block_goal_followup(
            db, conversation=conversation, input_id=input_id, reason="queue_paused"
        )
        return False
    try:
        agent_id = await require_queue_executable(db, conversation.id, context)
        policy = (
            await db.execute(
                select(Agent.runtime_profile, Agent.middleware_configs).where(Agent.id == agent_id)
            )
        ).one_or_none()
        if policy is None or not goal_setup_allowed(
            policy.runtime_profile, policy.middleware_configs or []
        ):
            await block_goal_followup(
                db, conversation=conversation, input_id=input_id, reason="policy_blocked"
            )
            return False
        denial = await queue_dispatch_denial(context, agent_id)
        if denial is not None:
            raise denial
        await refuse_run(db, tenant_id=context.tenant_id, agent_id=agent_id)
        await UsageLimits.check(
            db, Subject(context.tenant_id, context.org_id, context.user_id, agent_id)
        )
    except (HTTPException, AppError) as exc:
        reason = "usage_limit" if getattr(exc, "status", None) == 429 else "permission_revoked"
        await block_goal_followup(db, conversation=conversation, input_id=input_id, reason=reason)
        return False
    return True


async def automatic_run_can_start(
    db: AsyncSession, run: ConversationRun, context: OrgContext
) -> bool:
    """Final admission under the same locks and transaction as queued -> running."""
    key = (run.metadata_json or {}).get(INPUT_KEY)
    if key is None:
        return True
    conversation = await db.get(Conversation, run.conversation_id)
    if conversation is None:
        return False
    allowed = await allow_automatic_start(
        db, conversation=conversation, input_id=UUID(key), context=context
    )
    if allowed:
        return True
    from app.services.conversation_run_service import request_cancel_run

    await request_cancel_run(db, run, reason="goal_stopped")
    await db.commit()
    return False


async def _lock_denied_conversation(
    db: AsyncSession, conversation_id: UUID, scope: SessionTenant | OrgContext
) -> UUID | None:
    """Reuse a live conversation proof, or lock only the denied job's exact identity."""
    proof = live_proof(db)
    if proof is not None:
        if (
            proof.covers_conversation(conversation_id)
            and proof.scope.tenant_id == scope.tenant_id
            and proof.scope.user_id == scope.user_id
            and (not isinstance(scope, OrgContext) or proof.scope.org_id == scope.org_id)
        ):
            return proof.scope.org_id
        return None
    query = select(Conversation.org_id).where(
        Conversation.id == conversation_id,
        goal_reservation_owner_predicate(scope),
    )
    if isinstance(scope, OrgContext):
        query = query.where(Conversation.org_id == scope.org_id)
    return await db.scalar(query.with_for_update(of=Conversation))


async def stop_reservations_on_denial(
    db: AsyncSession, conversation_id: UUID, scope: SessionTenant | OrgContext, error: Exception
) -> bool:
    """Stop this owner's reservations in the caller's transaction, even after revocation."""
    status = error.status if isinstance(error, AppError) else getattr(error, "status_code", None)
    if scope.user_id is None or status not in {403, 404, 409} or block_reason(error) in TRANSIENT:
        return False
    org_id = await _lock_denied_conversation(db, conversation_id, scope)
    if org_id is None:
        return False
    owner = OrgContext(org_id=org_id, tenant_id=scope.tenant_id, user_id=scope.user_id)
    rows = await db.execute(
        select(ConversationGoal, GoalAttempt)
        .join(GoalAttempt, GoalAttempt.goal_id == ConversationGoal.id)
        .where(
            ConversationGoal.conversation_id == conversation_id,
            private_scope_predicate(ConversationGoal, owner),
            ConversationGoal.status == "active",
            GoalAttempt.status == "followup_reserved",
            GoalAttempt.goal_version == ConversationGoal.version,
            GoalAttempt.followup_input_id.is_not(None),
        )
        .options(
            load_only(
                ConversationGoal.id,
                ConversationGoal.conversation_id,
                ConversationGoal.user_id,
                ConversationGoal.org_id,
                ConversationGoal.tenant_id,
                ConversationGoal.version,
                ConversationGoal.revision,
                ConversationGoal.status,
                ConversationGoal.blocked_reason,
                raiseload=True,
            ),
            load_only(
                GoalAttempt.id,
                GoalAttempt.run_id,
                GoalAttempt.status,
                GoalAttempt.followup_input_id,
                raiseload=True,
            ),
        )
        .with_for_update(of=(ConversationGoal, GoalAttempt))
        .execution_options(populate_existing=True)
    )
    reservations = {attempt.followup_input_id: (goal, attempt) for goal, attempt in rows}
    if not reservations:
        return False
    inputs = await lock_many(
        db,
        LockClass.INPUT,
        select(ConversationRunInput)
        .where(
            ConversationRunInput.id.in_(reservations),
            ConversationRunInput.conversation_id == conversation_id,
            owned_input_predicate(owner),
            ConversationRunInput.source == GOAL_INPUT_SOURCE,
            ConversationRunInput.status.in_(("pending", "claimed")),
        )
        .options(
            load_only(
                ConversationRunInput.id,
                ConversationRunInput.status,
                ConversationRunInput.revision,
                raiseload=True,
            )
        )
        .order_by(ConversationRunInput.id)
        .with_for_update(of=ConversationRunInput)
        .execution_options(populate_existing=True),
    )
    for item in inputs:
        goal, attempt = reservations[item.id]
        await block_goal(db, goal, "permission_revoked", attempt=attempt)
        if item.status == "pending":
            item.status = "canceled"
            item.revision += 1
    return bool(inputs)
