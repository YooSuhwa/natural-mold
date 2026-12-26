"""Versioned goals, run receipts and follow-up reservations for private chat.

Every writer holds the conversation lock before accessing the goal. The normal
execution gateway obtains it after tenant, membership and agent locks. State,
evidence and notification intent are committed by the caller in one transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.emergency import refuse_run
from app.authz.conversation_input_scope import owned_input_predicate
from app.authz.conversation_steer_scope import steer_queue_input_scope
from app.authz.org_context import OrgContext
from app.authz.scoping import same_private_scope
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_runs.sources import AGENT_SOURCES, USER_STEER
from app.exceptions import AppError, ConflictError
from app.feature_settings import (
    CHAT_GOALS,
    GOAL_MAX_COST_USD,
    GOAL_MAX_FOLLOWUPS,
    GOAL_MAX_NO_PROGRESS,
    REGISTRY,
    decide,
    load_stored,
    numeric_limit,
)
from app.guardrails.pinning import admission_policy_for_run
from app.models.conversation import Conversation
from app.models.conversation_goal import ConversationGoal, GoalAttempt, GoalTransitionIntent
from app.models.conversation_run import RUN_TERMINAL_STATUSES, ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.token_usage import TokenUsage
from app.schemas.conversation_goal import GoalDetails, GoalResponse
from app.services import conversation_run_service
from app.services.steer_inputs import rollover_payload
from app.tenancy.limits import Subject, UsageLimits

if TYPE_CHECKING:
    from app.schemas.conversation_goal import GoalActionRequest, GoalWriteRequest


@dataclass(frozen=True, slots=True)
class GoalLimits:
    """How far a goal goes on its own here (``chat.goals.*`` within the company's caps)."""

    followups: int
    no_progress: int
    cost_usd: Decimal


async def goal_limits(db: AsyncSession, conversation: Conversation) -> GoalLimits:
    stored = await load_stored(db, _context(conversation))
    return GoalLimits(
        followups=numeric_limit(GOAL_MAX_FOLLOWUPS, stored),
        no_progress=numeric_limit(GOAL_MAX_NO_PROGRESS, stored),
        cost_usd=Decimal(numeric_limit(GOAL_MAX_COST_USD, stored)),
    )


async def followup_spend(db: AsyncSession, goal: ConversationGoal) -> Decimal:
    """What the goal's automatic follow-up runs have cost so far, in USD."""
    spent = await db.scalar(
        select(func.coalesce(func.sum(TokenUsage.estimated_cost), 0))
        .join(GoalAttempt, GoalAttempt.run_id == TokenUsage.run_id)
        .where(GoalAttempt.goal_id == goal.id, GoalAttempt.followup_ordinal.is_not(None))
    )
    return Decimal(spent or 0)


async def _followup_refused(
    db: AsyncSession, goal: ConversationGoal, limits: GoalLimits
) -> str | None:
    if goal.auto_followups >= limits.followups:
        return "followup_limit"
    if await followup_spend(db, goal) >= limits.cost_usd:
        return "cost_limit"
    return None


def _protected_goal_turn(run: ConversationRun, conversation: Conversation) -> bool:
    policy = admission_policy_for_run(run.metadata_json, conversation.tenant_id)
    return policy is not None and policy.mode != "off"


@dataclass(frozen=True)
class GoalSteerState:
    latest_received: int
    latest_applied: int
    has_unresolved: bool


async def _watermarks(
    db: AsyncSession, conversation_id: UUID, after_sequence: int = 0
) -> GoalSteerState:
    from app.services.conversation_run_steers import get_conversation_steer_watermarks

    state = await get_conversation_steer_watermarks(
        db, conversation_id, after_sequence=after_sequence
    )
    return GoalSteerState(state.latest_received, state.latest_applied, state.has_unresolved)


async def goal_enabled(db: AsyncSession, scope: Conversation | OrgContext) -> bool:
    """Whether goals are on for this organization (``chat.goals``).

    An organization enrolled through ``CONVERSATION_GOAL_ORG_IDS`` before the setting
    existed stays on while neither its company nor the organization has saved a choice.
    """
    if not settings.conversation_goals_enabled:
        return False
    if isinstance(scope, Conversation) and not await _agent_allows_goals(db, scope):
        return False
    context = OrgContext(org_id=scope.org_id, tenant_id=scope.tenant_id, user_id=scope.user_id)
    stored = await load_stored(db, context)
    if decide(CHAT_GOALS, stored).value is True:
        return True
    setting = REGISTRY[CHAT_GOALS]
    unsaved = stored.at("company", setting) is None and stored.at("organization", setting) is None
    return unsaved and scope.org_id in settings.conversation_goal_org_ids


async def _agent_allows_goals(db: AsyncSession, conversation: Conversation) -> bool:
    """The agent's own goal switch, as the conversation pinned it (or the agent has it now,
    before the conversation's first run pins a policy)."""
    from app.agent_runtime.runtime_policy import resolve_runtime_policy
    from app.models.agent import Agent
    from app.services.conversation_runtime_policy import snapshot_from_conversation

    pinned = snapshot_from_conversation(conversation)
    if pinned is not None:
        return pinned.effective.goals_allowed
    stored = await db.scalar(select(Agent.runtime_policy).where(Agent.id == conversation.agent_id))
    try:
        return resolve_runtime_policy(stored).effective.goals_allowed
    except ValueError:
        return True


def ordinary_conversation(conversation: Conversation) -> bool:
    return conversation.source in {"ui", "draft"} and conversation.side_chat_parent_id is None


async def goal_response(
    db: AsyncSession, conversation: Conversation, goal: ConversationGoal | None
) -> GoalResponse:
    return GoalResponse(
        enabled=(
            ordinary_conversation(conversation)
            and conversation.agent_lifecycle_state == "active"
            and conversation.agent_id is not None
            and await goal_enabled(db, conversation)
        ),
        goal=GoalDetails.model_validate(goal) if goal is not None else None,
    )


def _context(conversation: Conversation) -> OrgContext:
    return OrgContext(conversation.org_id, conversation.tenant_id, conversation.user_id)


def _conflict(code: str) -> ConflictError:
    return ConflictError(code, code)


async def get_goal(db: AsyncSession, conversation: Conversation) -> ConversationGoal | None:
    return await db.scalar(
        select(ConversationGoal).where(
            ConversationGoal.conversation_id == conversation.id,
            same_private_scope(ConversationGoal, conversation),
        )
    )


async def _check_edit(
    db: AsyncSession, conversation: Conversation, goal: ConversationGoal | None, revision: int
) -> None:
    if not ordinary_conversation(conversation) or not await goal_enabled(db, conversation):
        raise _conflict("goal_disabled")
    if (goal.revision if goal else 0) != revision:
        raise _conflict("goal_revision_conflict")


async def _invalidate_attempts(db: AsyncSession, goal: ConversationGoal) -> None:
    reservations = select(GoalAttempt.followup_input_id).where(
        GoalAttempt.goal_id == goal.id, GoalAttempt.status == "followup_reserved"
    )
    await db.execute(
        update(ConversationRunInput)
        .where(
            ConversationRunInput.id.in_(reservations),
            ConversationRunInput.source == "goal_followup",
            ConversationRunInput.status == "pending",
        )
        .values(status="canceled", revision=ConversationRunInput.revision + 1)
    )
    await db.execute(
        update(GoalAttempt)
        .where(
            GoalAttempt.goal_id == goal.id, GoalAttempt.status.in_(("pending", "followup_reserved"))
        )
        .values(status="superseded")
    )


async def save_goal(
    db: AsyncSession, conversation: Conversation, payload: GoalWriteRequest
) -> ConversationGoal:
    goal = await get_goal(db, conversation)
    await _check_edit(db, conversation, goal, payload.expected_revision)
    criteria = [item.model_dump(mode="json") for item in payload.criteria]
    if goal and goal.title == payload.title and goal.criteria == criteria:
        return goal
    from app.schemas.conversation_scope import ConversationPromotion
    from app.services.chat.conversations import promote_draft_conversation

    if goal is None:
        await _check_spend(db, conversation)
    marks = await _watermarks(db, conversation.id)
    seq = marks.latest_received
    if conversation.source == "draft":
        await promote_draft_conversation(
            db, ConversationPromotion(conversation.id, _context(conversation), payload.title)
        )
    predecessor = await _target_predecessor(db, conversation, goal)
    if goal is None:
        goal = ConversationGoal(
            conversation_id=conversation.id,
            user_id=conversation.user_id,
            org_id=conversation.org_id,
            tenant_id=conversation.tenant_id,
            version=1,
            revision=1,
            baseline_steer_seq=seq if predecessor is None else marks.latest_applied,
        )
        db.add(goal)
    else:
        await _invalidate_attempts(db, goal)
        goal.revision += 1
        goal.version += 1
    goal.title = payload.title
    goal.criteria = criteria
    goal.status = "active"
    goal.auto_followups = 0
    goal.no_progress_count = 0
    goal.latest_steer_seq = seq
    goal.last_evidence = None
    goal.blocked_reason = None
    await db.flush()
    if predecessor is not None:
        receipt = GoalAttempt(
            goal_id=goal.id,
            goal_version=goal.version,
            run_id=predecessor.id,
            steer_seq=seq,
            status="pending",
            requires_fresh_run=True,
        )
        db.add(receipt)
        await db.flush()
        predecessor.metadata_json = {
            **(predecessor.metadata_json or {}),
            "goal_attempt_id": str(receipt.id),
        }
        await db.flush()
    return goal


async def _target_predecessor(
    db: AsyncSession, conversation: Conversation, goal: ConversationGoal | None
) -> ConversationRun | None:
    query = select(ConversationRun).where(
        ConversationRun.conversation_id == conversation.id,
        same_private_scope(ConversationRun, conversation),
        ConversationRun.run_source == "CHAT",
        ConversationRun.invoker_type == "user",
        ConversationRun.source.in_(("chat", "start", "resume")),
    )
    active = await db.scalar(query.where(ConversationRun.is_active.is_(True)))
    if active or not goal or goal.status != "active":
        return active
    return await db.scalar(
        query.join(GoalAttempt, GoalAttempt.run_id == ConversationRun.id)
        .where(
            GoalAttempt.goal_id == goal.id,
            GoalAttempt.goal_version == goal.version,
            GoalAttempt.status.in_(("pending", "followup_reserved")),
        )
        .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
        .limit(1)
    )


async def _check_spend(db: AsyncSession, conversation: Conversation) -> None:
    await UsageLimits.check(
        db,
        Subject(
            conversation.tenant_id, conversation.org_id, conversation.user_id, conversation.agent_id
        ),
    )


async def _check_admission(db: AsyncSession, conversation: Conversation) -> None:
    from app.services.conversation_goal_interrupts import waiting_goal_input_reason

    agent_id = conversation.agent_id
    if agent_id is None:
        raise _conflict("goal_agent_unavailable")
    await refuse_run(db, tenant_id=conversation.tenant_id, agent_id=agent_id)
    await _check_spend(db, conversation)
    if conversation.queue_paused:
        raise _conflict("queue_paused")
    if reason := await waiting_goal_input_reason(
        db, conversation_id=conversation.id, context=_context(conversation)
    ):
        raise _conflict(reason)


async def _review_attempt(
    db: AsyncSession, conversation: Conversation, goal: ConversationGoal
) -> tuple[GoalAttempt, ConversationRun] | None:
    if (
        goal.status != "blocked"
        or not goal.last_evidence
        or goal.blocked_reason
        not in {"manual_review", "no_progress", "followup_limit", "cost_limit"}
    ):
        return None
    intent = GoalTransitionIntent
    row = (
        await db.execute(
            select(GoalAttempt, ConversationRun)
            .join(ConversationRun, ConversationRun.id == GoalAttempt.run_id)
            .join(intent, intent.run_id == GoalAttempt.run_id)
            .where(
                intent.goal_id == goal.id,
                intent.goal_version == goal.version,
                intent.goal_revision == goal.revision,
                intent.kind == "blocked",
                GoalAttempt.goal_id == goal.id,
                GoalAttempt.goal_version == goal.version,
                GoalAttempt.status == "blocked",
                GoalAttempt.requires_fresh_run.is_(False),
                ConversationRun.status == "completed",
                ConversationRun.is_active.is_(False),
                ConversationRun.agent_id == conversation.agent_id,
                same_private_scope(ConversationRun, conversation),
                ConversationRun.conversation_id == conversation.id,
            )
        )
    ).one_or_none()
    if not row:
        return None
    attempt, run = row
    if attempt.evidence != goal.last_evidence or _protected_goal_turn(run, conversation):
        return None
    latest = await db.scalar(
        select(ConversationRun.id)
        .where(
            ConversationRun.conversation_id == conversation.id,
            same_private_scope(ConversationRun, conversation),
        )
        .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
        .limit(1)
    )
    marks = await _watermarks(db, conversation.id, goal.baseline_steer_seq)
    if (
        latest != run.id
        or marks.has_unresolved
        or marks.latest_received != attempt.steer_seq
        or await _user_input_waits(db, conversation)
    ):
        return None
    return attempt, run


def _awaiting_owner(goal: ConversationGoal) -> bool:
    from app.schemas.conversation_goal_criteria import GoalEvidence

    if goal.blocked_reason != "manual_review" or not goal.last_evidence:
        return False
    checks = GoalEvidence.model_validate(goal.last_evidence).checks
    return (
        len(checks) == len(goal.criteria)
        and any(c["kind"] == "manual" for c in goal.criteria)
        and all(
            check.criterion_index == index
            and (
                (check.reason == "manual_review" and not check.passed)
                if goal.criteria[index]["kind"] == "manual"
                else (
                    check.passed
                    and check.reason == "verified"
                    and check.logical_path == goal.criteria[index]["logical_path"]
                )
            )
            for index, check in enumerate(checks)
        )
    )


async def populate_review(
    db: AsyncSession, conversation: Conversation, goal: ConversationGoal, details: GoalDetails
) -> None:
    from app.authz.artifact_scope import private_artifact_predicate
    from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact

    match = await _review_attempt(db, conversation, goal)
    if match is None:
        return
    _, run = match
    details.can_confirm = _awaiting_owner(goal)
    if not details.last_evidence or not any(
        c.reason == "artifact_missing" for c in details.last_evidence.checks
    ):
        return
    artifact = ConversationArtifact
    version = ArtifactVersion
    paths = await db.scalars(
        select(artifact.logical_path)
        .join(version, version.id == artifact.current_version_id)
        .where(
            private_artifact_predicate(_context(conversation)),
            artifact.conversation_id == conversation.id,
            artifact.agent_id == run.agent_id,
            artifact.assistant_msg_id == str(run.id),
            artifact.status == "ready",
            version.artifact_id == artifact.id,
            version.size_bytes > 0,
        )
        .order_by(artifact.logical_path)
    )
    details.candidate_paths = list(
        dict.fromkeys(
            path
            for path in paths
            if path
            and path == path.strip()
            and len(path) <= 500
            and all(part not in {"", ".", ".."} for part in path.split("/"))
            and "\\" not in path
            and all(ord(c) >= 32 for c in path)
        )
    )


async def _confirm_review(
    db: AsyncSession, conversation: Conversation, goal: ConversationGoal
) -> ConversationGoal:
    from app.schemas.conversation_goal_criteria import GoalEvidence
    from app.services.conversation_goal_evidence import inspect_goal_evidence

    match = await _review_attempt(db, conversation, goal)
    if not match or not _awaiting_owner(goal):
        raise _conflict("goal_action_unavailable")
    attempt, run = match
    fresh = await inspect_goal_evidence(
        db,
        conversation=conversation,
        run=run,
        criteria=goal.criteria,
        previous_evidence=goal.last_evidence,
    )
    if fresh != GoalEvidence.model_validate(goal.last_evidence):
        raise _conflict("goal_revision_conflict")
    for check in fresh.checks:
        if check.reason == "manual_review":
            check.passed = True
            check.reason = "confirmed_by_owner"
            check.source_run_id = run.id
    if not all(c.passed for c in fresh.checks):
        raise _conflict("goal_action_unavailable")
    fresh.all_passed = True
    fresh.progress = len(fresh.checks)
    goal.last_evidence = attempt.evidence = fresh.model_dump(mode="json")
    goal.status = attempt.status = "completed"
    goal.blocked_reason = None
    goal.revision += 1
    await _intent(db, goal, attempt, "completed")
    await db.flush()
    return goal


async def apply_goal_action(
    db: AsyncSession, conversation: Conversation, payload: GoalActionRequest
) -> ConversationGoal:
    goal = await get_goal(db, conversation)
    await _check_edit(db, conversation, goal, payload.expected_revision)
    if goal is None or goal.status in {"completed", "canceled"}:
        raise _conflict("goal_action_unavailable")
    if payload.action == "confirm":
        return await _confirm_review(db, conversation, goal)
    if payload.action == "resume":
        if goal.status not in {"paused", "blocked"}:
            raise _conflict("goal_action_unavailable")
        await _check_admission(db, conversation)
        marks = await _watermarks(db, conversation.id, goal.baseline_steer_seq)
        if marks.has_unresolved:
            raise _conflict("steer_pending")
        goal.latest_steer_seq = marks.latest_received
        goal.status = "active"
        await _resume_work(db, conversation, goal)
    else:
        if payload.action == "pause" and goal.status != "active":
            raise _conflict("goal_action_unavailable")
        await _invalidate_attempts(db, goal)
        goal.status = "paused" if payload.action == "pause" else "canceled"
    goal.blocked_reason = None
    goal.revision += 1
    await db.flush()
    return goal


async def _resume_work(
    db: AsyncSession, conversation: Conversation, goal: ConversationGoal
) -> None:
    """Continue previously admitted work after an explicit owner resume."""
    from app.services.conversation_goal_worker import enqueue_reserved_followup

    limits = await goal_limits(db, conversation)
    if await _user_input_waits(db, conversation):
        if goal.auto_followups >= limits.followups:
            raise _conflict("followup_limit")
        return
    active = await conversation_run_service.get_active_run(
        db, conversation_id=conversation.id, context=_context(conversation)
    )
    if active is not None:
        if goal.auto_followups >= limits.followups:
            raise _conflict("followup_limit")
        if (
            active.run_source != "CHAT"
            or active.invoker_type != "user"
            or active.source not in {"chat", "resume", "start"}
        ):
            raise _conflict("goal_run_ineligible")
        receipt = await db.scalar(
            select(GoalAttempt).where(
                GoalAttempt.goal_id == goal.id,
                GoalAttempt.goal_version == goal.version,
                GoalAttempt.run_id == active.id,
            )
        )
        if receipt is None:
            receipt = GoalAttempt(goal_id=goal.id, goal_version=goal.version, run_id=active.id)
            db.add(receipt)
        receipt.status = "pending"
        receipt.steer_seq = goal.latest_steer_seq
        receipt.requires_fresh_run = True
        await db.flush()
        active.metadata_json = {**(active.metadata_json or {}), "goal_attempt_id": str(receipt.id)}
        return
    last = await db.scalar(
        select(GoalAttempt)
        .join(ConversationRun, ConversationRun.id == GoalAttempt.run_id)
        .where(
            GoalAttempt.goal_id == goal.id,
            ConversationRun.conversation_id == conversation.id,
            ConversationRun.status.in_(RUN_TERMINAL_STATUSES),
        )
        .order_by(ConversationRun.created_at.desc(), GoalAttempt.goal_version.desc())
        .limit(1)
    )
    if last is None:
        if goal.auto_followups >= limits.followups:
            raise _conflict("followup_limit")
        return
    latest_owner_run = await db.scalar(
        select(ConversationRun)
        .where(
            ConversationRun.conversation_id == conversation.id,
            same_private_scope(ConversationRun, conversation),
            ConversationRun.run_source == "CHAT",
            ConversationRun.invoker_type == "user",
            ConversationRun.source.in_(("chat", "start", "edit", "regenerate", "resume")),
            ConversationRun.status.in_(RUN_TERMINAL_STATUSES),
        )
        .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
        .limit(1)
    )
    if latest_owner_run is None:
        raise _conflict("goal_run_ineligible")
    if _protected_goal_turn(latest_owner_run, conversation):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    if last.goal_version != goal.version or last.run_id != latest_owner_run.id:
        last = GoalAttempt(goal_id=goal.id, goal_version=goal.version, run_id=latest_owner_run.id)
        db.add(last)
    last.steer_seq = goal.latest_steer_seq
    last.requires_fresh_run = True
    if last.followup_input_id:
        queued = await db.get(ConversationRunInput, last.followup_input_id)
        if queued is None or queued.status != "canceled" or queued.run_id is not None:
            raise _conflict("goal_followup_already_claimed")
        queued.status = "pending"
        queued.revision += 1
        last.status = "followup_reserved"
        return
    if refused := await _followup_refused(db, goal, limits):
        raise _conflict(refused)
    goal.auto_followups += 1
    last.followup_ordinal = goal.auto_followups
    last.status = "followup_reserved"
    await db.flush()
    await enqueue_reserved_followup(db, conversation, goal, last)


async def pause_goal_for_history_change(db: AsyncSession, conversation: Conversation) -> None:
    if not ordinary_conversation(conversation):
        return
    goal = await get_goal(db, conversation)
    if goal is None or goal.status == "canceled":
        return
    await _invalidate_attempts(db, goal)
    goal.version += 1
    goal.status = "paused"
    goal.blocked_reason = "history_changed"
    goal.last_evidence = None
    goal.revision += 1
    await db.flush()


def _same_run_scope(conversation: Conversation, run: ConversationRun) -> bool:
    return (
        run.conversation_id == conversation.id
        and run.org_id == conversation.org_id
        and run.tenant_id == conversation.tenant_id
        and run.user_id == conversation.user_id
    )


async def _continue_blocked_goal_from_steer(
    db: AsyncSession, conversation: Conversation, run: ConversationRun, goal: ConversationGoal
) -> bool:
    """Only the exact rollover of the blocked goal's own completed attempt may resume it."""
    input_id = (run.metadata_json or {}).get("queue_input_id")
    if run.source != "chat" or not isinstance(input_id, str):
        return False
    try:
        queued_id = UUID(input_id)
    except ValueError:
        return False
    delivery = (
        await db.execute(
            select(ConversationRunSteer, ConversationRunInput)
            .join(ConversationRunInput, steer_queue_input_scope())
            .join(GoalAttempt, GoalAttempt.run_id == ConversationRunSteer.run_id)
            .join(ConversationRun, ConversationRun.id == GoalAttempt.run_id)
            .where(
                ConversationRunInput.id == queued_id,
                ConversationRunInput.source == "steer",
                ConversationRunInput.status == "pending",
                ConversationRunInput.agent_id == run.agent_id,
                owned_input_predicate(conversation),
                ConversationRunSteer.conversation_id == conversation.id,
                same_private_scope(ConversationRunSteer, conversation),
                ConversationRunSteer.status == "queued",
                ConversationRunSteer.source == USER_STEER,
                GoalAttempt.goal_id == goal.id,
                GoalAttempt.goal_version == goal.version,
                GoalAttempt.status == "blocked",
                ConversationRun.status == "completed",
            )
        )
    ).one_or_none()
    if delivery is None:
        return False
    steer, queued = delivery
    return (
        queued.input_payload == rollover_payload(steer.text, steer.resource_context)
        and queued.attachment_ids == list(steer.attachment_ids or [])
        and queued.image_description_admission == steer.image_description_admission
    )


async def capture_goal_attempt(
    db: AsyncSession, *, conversation: Conversation, run: ConversationRun
) -> GoalAttempt | None:
    if not (
        ordinary_conversation(conversation)
        and await goal_enabled(db, conversation)
        and _same_run_scope(conversation, run)
        and run.run_source == "CHAT"
        and run.source in {"chat", "start", "resume"}
    ):
        return None
    goal = await get_goal(db, conversation)
    if goal is None:
        return None
    if (
        goal.status == "blocked"
        and goal.blocked_reason == "steer_pending"
        and await _continue_blocked_goal_from_steer(db, conversation, run, goal)
    ):
        goal.status = "active"
        goal.blocked_reason = None
        goal.revision += 1
    if run.source == "resume":
        parent = await db.scalar(
            select(GoalAttempt).where(
                GoalAttempt.goal_id == goal.id,
                GoalAttempt.goal_version == goal.version,
                GoalAttempt.run_id == run.parent_run_id,
                GoalAttempt.status.in_(("blocked", "pending")),
            )
        )
        if parent is None:
            return None
        if goal.status == "blocked" and goal.blocked_reason in {
            "approval_pending",
            "input_required",
        }:
            goal.status = "active"
            goal.blocked_reason = None
            goal.revision += 1
    if goal.status != "active":
        return None
    existing = await db.scalar(
        select(GoalAttempt).where(
            GoalAttempt.goal_id == goal.id,
            GoalAttempt.goal_version == goal.version,
            GoalAttempt.run_id == run.id,
        )
    )
    if existing:
        return existing
    await db.execute(
        update(GoalAttempt)
        .where(
            GoalAttempt.goal_id == goal.id,
            GoalAttempt.goal_version == goal.version,
            GoalAttempt.status == "pending",
        )
        .values(status="superseded")
    )
    state = await _watermarks(db, conversation.id, goal.baseline_steer_seq)
    goal.latest_steer_seq = state.latest_received
    attempt = GoalAttempt(
        goal_id=goal.id,
        goal_version=goal.version,
        run_id=run.id,
        steer_seq=state.latest_received,
        status="pending",
    )
    db.add(attempt)
    await db.flush()
    return attempt


def add_goal_transition(
    db: AsyncSession,
    goal: ConversationGoal,
    run_id: UUID,
    kind: Literal["completed", "blocked", "approval_requested"],
    interrupt_id: str | None,
) -> GoalTransitionIntent:
    intent = GoalTransitionIntent(
        id=uuid4(),
        goal_id=goal.id,
        goal_version=goal.version,
        goal_revision=goal.revision,
        run_id=run_id,
        kind=kind,
        payload={
            "conversation_id": str(goal.conversation_id),
            "goal_id": str(goal.id),
            "goal_version": goal.version,
            "goal_revision": goal.revision,
            "run_id": str(run_id),
            "blocked_reason": goal.blocked_reason,
            "interrupt_id": interrupt_id,
            "evidence": (
                None
                if kind == "blocked" and goal.blocked_reason == "permission_revoked"
                else goal.last_evidence
            ),
        },
    )
    db.add(intent)
    return intent


async def _intent(
    db: AsyncSession,
    goal: ConversationGoal,
    attempt: GoalAttempt,
    kind: Literal["completed", "blocked", "approval_requested"],
    interrupt_id: str | None = None,
) -> None:
    from app.services.chat_notification_outbox import enqueue_goal_transition

    intent = add_goal_transition(db, goal, attempt.run_id, kind, interrupt_id)
    artifact_id = version_id = None
    if kind == "completed" and goal.last_evidence:
        from app.schemas.conversation_goal_criteria import GoalEvidence

        evidence = GoalEvidence.model_validate(goal.last_evidence)
        first = next((item for item in evidence.checks if item.passed and item.version_id), None)
        if first:
            artifact_id, version_id = first.artifact_id, first.version_id
    await enqueue_goal_transition(
        db,
        goal_intent_id=intent.id,
        goal_id=goal.id,
        version=goal.version,
        revision=goal.revision,
        kind=kind,
        tenant_id=goal.tenant_id,
        org_id=goal.org_id,
        user_id=goal.user_id,
        conversation_id=goal.conversation_id,
        run_id=attempt.run_id,
        artifact_id=artifact_id,
        version_id=version_id,
    )


async def block_goal(
    db: AsyncSession,
    goal: ConversationGoal,
    reason: str,
    *,
    attempt: GoalAttempt | None = None,
    interrupt_id: str | None = None,
) -> None:
    if goal.status != "active":
        return
    if reason == "approval_pending" and attempt is not None and interrupt_id:
        from app.services.conversation_goal_interrupts import goal_interrupt_reason

        reason = await goal_interrupt_reason(
            db,
            conversation_id=goal.conversation_id,
            run_id=attempt.run_id,
            interrupt_id=interrupt_id,
            context=OrgContext(goal.org_id, goal.tenant_id, goal.user_id),
        )
    goal.status = "blocked"
    goal.blocked_reason = reason
    goal.revision += 1
    if attempt:
        attempt.status = "blocked"
        await _intent(
            db,
            goal,
            attempt,
            "approval_requested" if reason == "approval_pending" else "blocked",
            interrupt_id,
        )
    await db.flush()


async def _user_input_waits(db: AsyncSession, conversation: Conversation) -> bool:
    return bool(
        await db.scalar(
            select(ConversationRunInput.id)
            .where(
                ConversationRunInput.conversation_id == conversation.id,
                owned_input_predicate(conversation),
                ConversationRunInput.status == "pending",
                ConversationRunInput.source != "goal_followup",
                ConversationRunInput.source.notin_(AGENT_SOURCES),
            )
            .limit(1)
        )
    )


async def evaluate_goal_attempt(
    db: AsyncSession,
    *,
    conversation: Conversation,
    run: ConversationRun,
    context: OrgContext | None = None,
) -> tuple[ConversationGoal, GoalAttempt] | None:
    """Settle one committed terminal run while holding the authorized conversation lock."""
    from app.services.conversation_goal_evidence import inspect_goal_evidence
    from app.services.conversation_run_steer_rollover import awaits_settlement

    if (
        not _same_run_scope(conversation, run)
        or run.is_active
        or run.status not in RUN_TERMINAL_STATUSES
    ):
        return None
    goal = await get_goal(db, conversation)
    if goal is None or goal.status != "active":
        return None
    attempt = await db.scalar(
        select(GoalAttempt).where(
            GoalAttempt.goal_id == goal.id,
            GoalAttempt.goal_version == goal.version,
            GoalAttempt.run_id == run.id,
        )
    )
    if attempt is None or attempt.status not in {"pending", "followup_reserved"}:
        return None
    if attempt.status == "followup_reserved":
        if _protected_goal_turn(run, conversation):
            await block_goal(db, goal, "policy_blocked", attempt=attempt)
            return None
        return goal, attempt

    marks = await _watermarks(db, conversation.id, goal.baseline_steer_seq)
    goal.latest_steer_seq = marks.latest_received
    reason = None
    if not await goal_enabled(db, conversation):
        reason = "feature_disabled"
    elif run.status != "completed":
        reason = "approval_pending" if run.status == "interrupted" else "run_" + run.status
    elif marks.has_unresolved:
        if await awaits_settlement(db, run.id):
            return None
        reason = "steer_pending"
    elif await _user_input_waits(db, conversation):
        attempt.status = "superseded"
        await db.flush()
        return None
    if reason:
        await block_goal(db, goal, reason, attempt=attempt, interrupt_id=run.interrupt_id)
        return None
    if attempt.requires_fresh_run or attempt.steer_seq != marks.latest_received:
        attempt.steer_seq = marks.latest_received
        attempt.requires_fresh_run = True
        goal.last_evidence = None
    else:
        previous = await db.scalar(
            select(GoalAttempt.evidence)
            .where(
                GoalAttempt.goal_id == goal.id,
                GoalAttempt.goal_version == goal.version,
                GoalAttempt.steer_seq == attempt.steer_seq,
                GoalAttempt.id != attempt.id,
                GoalAttempt.evidence.is_not(None),
            )
            .order_by(GoalAttempt.created_at.desc(), GoalAttempt.id.desc())
            .limit(1)
        )
        try:
            evidence = await inspect_goal_evidence(
                db,
                conversation=conversation,
                run=run,
                criteria=goal.criteria,
                previous_evidence=previous,
            )
        except AppError:
            await block_goal(db, goal, "permission_revoked", attempt=attempt)
            return None
        attempt.evidence = evidence.model_dump(mode="json")
        goal.last_evidence = attempt.evidence
        if evidence.all_passed:
            goal.status = "completed"
            goal.revision += 1
            attempt.status = "completed"
            await _intent(db, goal, attempt, "completed")
            await db.flush()
            return None
        prior_progress = (previous or {}).get("progress", 0)
        goal.no_progress_count = (
            0 if evidence.progress > prior_progress else goal.no_progress_count + 1
        )
    limits = await goal_limits(db, conversation)
    if any(c.get("kind") == "manual" for c in goal.criteria):
        reason = "manual_review"
    elif goal.no_progress_count >= limits.no_progress:
        reason = "no_progress"
    elif _protected_goal_turn(run, conversation):
        reason = "policy_blocked"
    elif refused := await _followup_refused(db, goal, limits):
        reason = refused
    else:
        try:
            await _check_admission(db, conversation)
        except AppError as exc:
            reason = (
                exc.code
                if exc.code in {"approval_pending", "input_required", "queue_paused"}
                else "usage_limit"
                if exc.status == 429
                else "policy_blocked"
            )
    if reason:
        await block_goal(db, goal, reason, attempt=attempt)
        return None
    goal.auto_followups += 1
    goal.revision += 1
    attempt.followup_ordinal = goal.auto_followups
    attempt.status = "followup_reserved"
    await db.flush()
    return goal, attempt


async def _reservation(
    db: AsyncSession, conversation: Conversation, input_id: UUID
) -> tuple[ConversationGoal, GoalAttempt] | None:
    result = (
        await db.execute(
            select(ConversationGoal, GoalAttempt)
            .join(GoalAttempt, GoalAttempt.goal_id == ConversationGoal.id)
            .where(
                ConversationGoal.conversation_id == conversation.id,
                same_private_scope(ConversationGoal, conversation),
                ConversationGoal.status == "active",
                GoalAttempt.goal_version == ConversationGoal.version,
                GoalAttempt.status == "followup_reserved",
                GoalAttempt.followup_input_id == input_id,
            )
        )
    ).one_or_none()
    return None if result is None else (result[0], result[1])


async def verify_goal_followup(
    db: AsyncSession, *, conversation: Conversation, input_id: UUID
) -> bool:
    reservation = await _reservation(db, conversation, input_id)
    if reservation is None:
        return False
    goal, attempt = reservation
    if not ordinary_conversation(conversation) or not await goal_enabled(db, conversation):
        await block_goal(db, goal, "feature_disabled", attempt=attempt)
        return False
    state = await _watermarks(db, conversation.id, goal.baseline_steer_seq)
    if state.has_unresolved or state.latest_received != attempt.steer_seq:
        await block_goal(
            db, goal, "steer_pending" if state.has_unresolved else "steer_changed", attempt=attempt
        )
        return False
    if await _user_input_waits(db, conversation):
        attempt.status = "superseded"
        await db.flush()
        return False
    return True


async def block_goal_followup(
    db: AsyncSession, *, conversation: Conversation, input_id: UUID, reason: str
) -> None:
    reservation = await _reservation(db, conversation, input_id)
    if reservation:
        goal, attempt = reservation
        await block_goal(db, goal, reason, attempt=attempt)
