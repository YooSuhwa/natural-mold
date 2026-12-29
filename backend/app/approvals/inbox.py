"""Deciding outside the chat: the approval inbox and the expiry sweep (plan 17.2).

An inbox decision goes through the very path the chat card's answer takes
(``resume_conversation``): the same allow-list check, the restoration of masked
arguments, the execution proof (company and organization membership, agent lifecycle),
the resumed run and the compare-and-set on the request, only with ``channel="inbox"``.
Before that, the request must still be pending and unexpired, and the run's checkpoint
must still hold the interrupt with the very arguments the decider was shown. A protected
chat accepts an answer only as the chat's own command (``submit_ag_ui_run``), so the inbox
sends that command and the memo and edited arguments pass the same protection checks.

The sweep ends requests past ``expires_at`` as ``expired`` ("승인 만료"): the run resumes
with a rejection so the agent closes its turn, and the subject hears about it. When the run
can no longer resume, whatever waited for it ends right away. Requests an hour from expiry
notify their decider once.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from ag_ui.core import RunAgentInput
from fastapi import Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.langgraph_pending_inputs import PendingInputStateUnavailable
from app.approvals import registrations, service
from app.approvals.independent_visibility import independent_job_approval_is_current
from app.approvals.recording import INBOX_LINK
from app.approvals.waiters import abandon_best_effort
from app.authz.conversation_scope import load_private_conversation
from app.authz.notifications import Target, notify
from app.authz.org_context import OrgContext
from app.database import SessionTenant, async_session, platform_session, tenant_session
from app.dependencies import CurrentUser
from app.exceptions import AppError, ConflictError
from app.models.approval_request import ApprovalRequest
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.user import User
from app.services import conversation_run_service
from app.services.conversation_resume_redaction import contains_redaction
from app.services.conversation_run_steers import resuming_without_decision, review_held_steers

logger = logging.getLogger(__name__)

EXPIRED_MESSAGE: Final = "승인 요청이 만료되어 실행하지 않았습니다."


@dataclass(slots=True)
class InboxError(Exception):
    code: str
    message: str
    status: int = 409

    def as_app_error(self) -> AppError:
        return AppError(self.code, self.message, status=self.status)


async def _waiting(
    db: AsyncSession, conversation: Conversation, context: OrgContext, row: ApprovalRequest
) -> dict[str, Any]:
    """What the request's run still waits for, by interrupt ID."""
    from app.services.conversation_pending_interrupts import (
        _checkpoint_interrupts,
        load_pending_interrupt_tasks,
    )

    tasks = await load_pending_interrupt_tasks(
        db, conversation, user_id=context.user_id, context=context, raise_on_unavailable=True
    )
    if not tasks:
        return {}
    task = tasks[0]
    waiting = {interrupt["id"]: interrupt["value"] for interrupt in task["interrupts"]}
    value = waiting.get(row.interrupt_id)
    if value is None:
        return waiting if task["id"] == str(row.run_id) else {}

    current = None
    if task["id"] != str(row.run_id):
        current = await conversation_run_service.get_run_for_user(
            db, conversation_id=conversation.id, run_id=uuid.UUID(task["id"]), context=context
        )
        if current is None or current.source != "resume" or current.parent_run_id != row.run_id:
            return {}
    elif service.args_digest(value) == row.args_digest:
        return waiting

    pending = [
        service.PendingInterrupt(item["id"], item["value"], item["ns"])
        for item in await _checkpoint_interrupts(
            conversation,
            db,
            context,
            raise_on_unavailable=current is not None
            or contains_redaction(value.get("action_requests")),
        )
    ]
    match = next((item for item in pending if service.matches_interrupt(row, item)), None)
    if match is None:
        return waiting if current is None else {}
    if current is not None:
        moved = await service.carry_pending(db, current, pending)
        if row not in moved:
            return {}
    waiting[row.interrupt_id] = match.payload
    return waiting


async def close(db: AsyncSession, row: ApprovalRequest, reason: str) -> None:
    """Retire a pending request whose run no longer waits for it (no decision made)."""
    closed = await db.scalar(
        update(ApprovalRequest)
        .where(ApprovalRequest.id == row.id, ApprovalRequest.status == "pending")
        .values(status="canceled", reason=reason, decided_at=service.now())
        .returning(ApprovalRequest.id)
        .execution_options(synchronize_session=False)
    )
    if closed is None:
        return
    await review_held_steers(db, row.run_id, row.interrupt_id)
    if row.room_assignment_id is not None and row.run_id is not None:
        from app.services.room_followup_review import mark_followup_review

        await mark_followup_review(
            db, assignment_id=row.room_assignment_id, source_run_id=row.run_id, placement="held"
        )
    await db.commit()
    await abandon_best_effort(SessionTenant(row.tenant_id), [row.id])


def _check_decisions(row: ApprovalRequest, decisions: Sequence[Mapping[str, Any]]) -> None:
    if len(decisions) != len(row.actions):
        raise InboxError("invalid_decision", "one decision per action is required", 422)
    for decision, action in zip(decisions, row.actions, strict=True):
        if decision.get("type") not in action.get("allowed_decisions", []):
            raise InboxError("invalid_decision", f"{decision.get('type')} is not allowed here", 422)


async def _asked_by_protected_chat(db: AsyncSession, row: ApprovalRequest) -> bool:
    from app.guardrails.pinning import admission_policy_for_run

    run = await db.get(ConversationRun, row.run_id)
    policy = admission_policy_for_run(run.metadata_json, row.tenant_id) if run else None
    return policy is not None and policy.mode != "off" and policy.surface == "web_chat"


async def _answer_protected_chat(
    db: AsyncSession,
    *,
    row: ApprovalRequest,
    conversation: Conversation,
    decisions: Sequence[Mapping[str, Any]],
    user: CurrentUser,
    context: OrgContext,
    request: Request,
) -> None:
    """Send the answer the chat's own card would send, under the chat's protection checks."""
    from app.services.ag_ui_commands import AgUiRunBinding
    from app.services.ag_ui_server_submission import resume_command, server_run_id
    from app.services.ag_ui_submission import submit_ag_ui_run
    from app.services.conversation_resume_decisions import STALE

    run_id = row.run_id
    answer = {
        "interruptId": row.interrupt_id,
        "status": "resolved",
        "payload": {"decisions": [dict(d) for d in decisions]},
    }

    async def answers_this_request(binding: AgUiRunBinding) -> None:
        resumed = await db.scalar(
            select(ConversationRun.parent_run_id).where(ConversationRun.id == binding.run_id)
        )
        if resumed != run_id:
            raise InboxError("approval_stale", "another run now waits in this conversation")

    try:
        await submit_ag_ui_run(
            db,
            request=request,
            context=context,
            user=user,
            conversation=conversation,
            run_input=RunAgentInput.model_validate(
                {
                    **resume_command(conversation.id, row.id, [answer]),
                    "runId": server_run_id("moldy-inbox-", row.id),
                }
            ),
            before_commit=answers_this_request,
            approval_channel="inbox",
        )
    except ConflictError as exc:
        if exc.code in (STALE, "AG_UI_RUN_ID_CONFLICT"):
            raise InboxError("approval_stale", exc.message) from exc
        raise


async def _respond(
    db: AsyncSession,
    *,
    row: ApprovalRequest,
    conversation: Conversation,
    decisions: Sequence[Mapping[str, Any]],
    user: CurrentUser,
    context: OrgContext,
    request: Request | None,
    channel: str,
) -> None:
    from app.schemas.conversation_resume import InputRespondParams
    from app.services import chat_service, conversation_resume_execution
    from app.services.conversation_resume_validation import ResumeRefused

    await chat_service.require_executable_conversation(db, conversation.id, context)
    await db.refresh(row)
    if row.status != "pending":
        raise InboxError("approval_stale", f"the approval request is already {row.status}")
    try:
        waiting = await _waiting(db, conversation, context, row)
    except PendingInputStateUnavailable:
        raise InboxError(
            "approval_check_unavailable",
            "지금은 승인 요청을 확인할 수 없어요. 잠시 뒤 결정을 다시 보내 주세요.",
            503,
        ) from None
    value = waiting.get(row.interrupt_id)
    if value is None and await conversation_run_service.get_active_run(
        db, conversation_id=conversation.id, context=context
    ):
        raise InboxError("approval_busy", "the run is continuing with an earlier decision")
    if value is None or service.args_digest(value) != row.args_digest:
        if channel == "inbox":
            await close(db, row, "no_longer_pending" if value is None else "arguments_changed")
        raise InboxError("approval_stale", "the run no longer waits for the reviewed arguments")
    if channel == "inbox" and request is not None and await _asked_by_protected_chat(db, row):
        if len(waiting) > 1:
            raise InboxError("approval_in_chat", "the chat answers these requests together")
        await _answer_protected_chat(
            db,
            row=row,
            conversation=conversation,
            decisions=decisions,
            user=user,
            context=context,
            request=request,
        )
        return
    try:
        await conversation_resume_execution.resume_conversation(
            conversation=conversation,
            params=InputRespondParams(
                interrupt_id=row.interrupt_id,
                namespace=list(row.namespace or []),
                response={"decisions": [dict(d) for d in decisions]},
            ),
            request_id=f"approval:{row.id}",
            request=request,
            db=db,
            user=user,
            context=context,
            approval_channel=channel,
            approval_run_id=row.run_id,
        )
    except ResumeRefused as exc:
        status = exc.status_code if exc.status_code >= 400 else 409
        raise InboxError(exc.code, exc.message, status) from exc


async def decide(
    db: AsyncSession,
    *,
    approval_id: uuid.UUID,
    decisions: Sequence[Mapping[str, Any]],
    user: CurrentUser,
    context: OrgContext,
    request: Request | None,
) -> ApprovalRequest:
    """The decider's answer from the inbox; resumes the run (``InboxError`` otherwise)."""
    row = await db.get(ApprovalRequest, approval_id)
    if row is None or not await _decides(db, row, user, context):
        raise InboxError("approval_not_found", "approval request not found", 404)
    if not await independent_job_approval_is_current(db, row, context):
        raise InboxError("approval_not_found", "approval request not found", 404)
    if row.status != "pending":
        raise InboxError("approval_stale", f"the approval request is already {row.status}")
    if service.aware(row.expires_at) <= service.now():
        raise InboxError("approval_expired", "the approval request has expired")
    _check_decisions(row, decisions)
    if row.kind == "skill_intake_review":
        from app.skills.intake.review import decide as review

        return await review(db, context, row, decisions)
    if row.source == "room":
        from app.approvals.room_waits import decide_room_approval

        try:
            await decide_room_approval(db, row, decisions=decisions, actor=context)
        except AppError as exc:
            if exc.status in (403, 404):
                raise InboxError("approval_not_found", "approval request not found", 404) from exc
            raise
        await db.commit()
        await db.refresh(row)
        return row
    if row.kind == "registration":
        return await _decide_registration(db, row, decisions, user=user)
    if row.kind == "business":
        return await _decide_business(db, row, decisions, user=user, context=context)
    if row.conversation_id is None:
        raise InboxError("approval_not_found", "approval request not found", 404)
    conversation = await load_private_conversation(db, row.conversation_id, context)
    if conversation is None:
        raise InboxError("approval_not_found", "approval request not found", 404)
    await _respond(
        db,
        row=row,
        conversation=conversation,
        decisions=decisions,
        user=user,
        context=context,
        request=request,
        channel="inbox",
    )
    await db.refresh(row)
    return row


async def _decides(
    db: AsyncSession, row: ApprovalRequest, user: CurrentUser, context: OrgContext
) -> bool:
    """A registration is decided by administrators, anything else by its one decider."""
    if row.kind == "skill_intake_review":
        return (
            row.org_id == context.org_id
            and row.subject_user_id != context.user_id
            and await registrations.can_decide(db, row, context)
        )
    if row.kind == "registration":
        return await registrations.can_decide(db, row, context)
    return row.decider_user_id == user.id


async def _decide_registration(
    db: AsyncSession,
    row: ApprovalRequest,
    decisions: Sequence[Mapping[str, Any]],
    *,
    user: CurrentUser,
) -> ApprovalRequest:
    """A tool or MCP server a member registered (tool-governance-plan 3.7)."""
    if len(decisions) != 1:
        raise InboxError("invalid_decision", "one decision per registration", 422)
    decision = decisions[0]
    try:
        await registrations.decide(
            db,
            row,
            decision=str(decision.get("type")),
            message=decision.get("message"),
            actor_id=user.id,
        )
    except registrations.RegistrationStale as exc:
        await db.commit()
        raise InboxError("approval_stale", str(exc)) from exc
    except service.ApprovalStale as exc:
        await db.rollback()
        raise InboxError("approval_stale", f"the approval request is already {exc.status}") from exc
    await db.commit()
    await db.refresh(row)
    if row.resource_type == "mcp_server":
        from app.agent_runtime.mcp_cache import clear_mcp_tool_cache

        await clear_mcp_tool_cache()
    return row


async def _decide_business(
    db: AsyncSession,
    row: ApprovalRequest,
    decisions: Sequence[Mapping[str, Any]],
    *,
    user: CurrentUser,
    context: OrgContext,
) -> ApprovalRequest:
    """A workflow approval node (순번 23): one decision, the run continues (no resume)."""
    from app.workflows import approvals as workflow_approvals

    if row.org_id != context.org_id or len(decisions) != 1:
        raise InboxError("approval_not_found", "approval request not found", 404)
    decision = decisions[0]
    try:
        await workflow_approvals.decide(
            db,
            row,
            decision=str(decision.get("type")),
            comment=decision.get("message"),
            actor_id=user.id,
        )
    except service.ApprovalStale as exc:
        await db.rollback()
        raise InboxError("approval_stale", f"the approval request is already {exc.status}") from exc
    except workflow_approvals.AnswerRequired as exc:
        raise InboxError("answer_required", "an answer is required", 422) from exc
    await db.commit()
    await db.refresh(row)
    return row


@dataclass(frozen=True, slots=True)
class _Due:
    id: uuid.UUID
    tenant_id: uuid.UUID
    org_id: uuid.UUID | None
    subject_user_id: uuid.UUID
    conversation_id: uuid.UUID | None
    expires_at: datetime


async def _due(
    kind: str,
    *,
    after: tuple[datetime, uuid.UUID] | None = None,
    through: datetime | None = None,
) -> list[_Due]:
    async with platform_session("scheduler.approval_expiry", maker=async_session) as db:
        rows = await (
            service.due_for_expiry(db, after=after, through=through)
            if kind == "expiry"
            else service.due_for_notice(db, after=after)
        )
        found = await db.execute(
            select(Conversation.id, Conversation.org_id).where(
                Conversation.id.in_({r.conversation_id for r in rows if r.conversation_id})
            )
        )
        orgs: dict[uuid.UUID, uuid.UUID | None] = {cid: org for cid, org in found.tuples()}  # noqa: C416
        return [
            _Due(
                r.id,
                r.tenant_id,
                (orgs.get(r.conversation_id) if r.conversation_id else None) or r.org_id,
                r.subject_user_id,
                r.conversation_id,
                r.expires_at,
            )
            for r in rows
        ]


async def _subject(db: AsyncSession, user_id: uuid.UUID) -> CurrentUser | None:
    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        return None
    return CurrentUser(id=user.id, email=user.email, name=user.name)


async def _expire_room(db: AsyncSession, row: ApprovalRequest, context: OrgContext) -> None:
    from app.approvals.room_waits import decide_room_approval, retire_unresumable

    approval_id = row.id
    rejections = [{"type": "reject"} for _ in row.actions]
    try:
        await decide_room_approval(db, row, decisions=rejections, actor=context, expiry=True)
    except (InboxError, AppError) as exc:
        if exc.status >= 500:
            raise
        revoked = exc.status in (403, 404)
        await db.rollback()
        refreshed = await db.get(ApprovalRequest, approval_id)
        if refreshed is None:
            return
        row = refreshed
        if not await retire_unresumable(db, row, revoked=revoked):
            return
    if row.status == "expired":
        await notify(
            db,
            kind="approval.decided",
            recipients=[row.decider_user_id],
            tenant_id=row.tenant_id,
            org_id=row.org_id,
            target=Target("approval_request", row.id, row.agent_name),
            payload={"status": "expired", "source": row.source},
            link=INBOX_LINK,
        )
    await db.commit()


async def _expire_one(due: _Due) -> bool:
    if due.org_id is None:
        return False
    context = OrgContext(org_id=due.org_id, tenant_id=due.tenant_id, user_id=due.subject_user_id)
    async with tenant_session(context, maker=async_session) as db:
        row = await db.get(ApprovalRequest, due.id)
        if row is None or row.status != "pending":
            return False
        if row.source == "room":
            await _expire_room(db, row, context)
            return True
        if not await independent_job_approval_is_current(db, row, context):
            await close(db, row, "independent_job_unavailable")
            return True
        if row.kind == "business":
            from app.workflows import approvals as workflow_approvals

            await workflow_approvals.expire(db, row)
            await db.commit()
            return True
        if row.kind == "skill_intake_review":
            from app.models.skill_intake import SkillIntake
            from app.skills.intake.notices import status

            intake = await db.scalar(
                select(SkillIntake)
                .filter_by(approval_id=row.id, state="awaiting_review")
                .with_for_update()
            )
            if intake:
                await status(db, intake, "expired")
            await db.execute(
                update(SkillIntake)
                .where(SkillIntake.approval_id == row.id, SkillIntake.state == "awaiting_review")
                .values(state="expired")
            )
            await db.execute(
                update(ApprovalRequest)
                .where(ApprovalRequest.id == row.id, ApprovalRequest.status == "pending")
                .values(status="expired")
            )
            await db.commit()
            return True
        if row.kind == "registration":
            await registrations.expire(db, row)
            await db.commit()
            return True
        user = await _subject(db, due.subject_user_id)
        conversation: Conversation | None = None
        if user is not None:
            try:
                if due.conversation_id is not None:
                    conversation = await load_private_conversation(db, due.conversation_id, context)
            except AppError:
                await db.rollback()
        rejections = [{"type": "reject", "message": EXPIRED_MESSAGE} for _ in row.actions]
        resumable = conversation is not None and all(
            "reject" in action.get("allowed_decisions", []) for action in row.actions
        )
        try:
            if resumable and user is not None and conversation is not None:
                with resuming_without_decision():
                    await _respond(
                        db,
                        row=row,
                        conversation=conversation,
                        decisions=rejections,
                        user=user,
                        context=context,
                        request=None,
                        channel="expiry",
                    )
        except (InboxError, AppError) as exc:
            await db.rollback()
            if isinstance(exc, InboxError) and exc.code == "approval_busy":
                return False
            logger.info("expired approval %s not resumed: %s", due.id, exc)
        await db.refresh(row)
        if row.status == "pending" and row.run_id is not None:
            await service.claim(
                db,
                service.Claim(
                    row.run_id,
                    {row.interrupt_id: ["reject"] * len(row.actions)},
                    "expiry",
                    None,
                ),
            )
        if row.status != "expired":
            return True
        await review_held_steers(db, row.run_id, row.interrupt_id)
        await notify(
            db,
            kind="approval.decided",
            recipients=[row.subject_user_id],
            tenant_id=row.tenant_id,
            org_id=row.org_id,
            target=Target("approval_request", row.id, row.agent_name),
            payload={"status": "expired", "source": row.source},
            link=INBOX_LINK,
        )
        await db.commit()
        if row.resumed_run_id is None:
            await abandon_best_effort(SessionTenant(row.tenant_id), [row.id])
        return True


async def expire_due() -> int:
    """End requests due when the sweep began, deferring active conversations."""
    handled = 0
    through = service.now()
    after = None
    while batch := await _due("expiry", after=after, through=through):
        for due in batch:
            try:
                if await _expire_one(due):
                    handled += 1
            except Exception:
                logger.exception("approval expiry failed approval_id=%s", due.id)
        after = (batch[-1].expires_at, batch[-1].id)
    return handled


async def _expiring_requests() -> AsyncIterator[_Due]:
    after = None
    while batch := await _due("notice", after=after):
        for due in batch:
            yield due
        after = (batch[-1].expires_at, batch[-1].id)


async def notify_expiring() -> int:
    sent = 0
    async for due in _expiring_requests():
        async with tenant_session(
            SessionTenant(due.tenant_id, due.subject_user_id), maker=async_session
        ) as db:
            row = await db.get(ApprovalRequest, due.id)
            if row is None or row.status != "pending" or row.expiring_notified_at is not None:
                continue
            if row.kind == "tool" and due.org_id is not None:
                context = OrgContext(
                    org_id=due.org_id, tenant_id=due.tenant_id, user_id=due.subject_user_id
                )
                try:
                    current = await independent_job_approval_is_current(db, row, context)
                except AppError as exc:
                    if exc.status < 500:
                        raise
                    logger.warning(
                        "Approval permission check will retry for approval_id=%s", due.id
                    )
                    continue
                if not current:
                    if row.source == "room":
                        continue
                    await close(db, row, "independent_job_unavailable")
                    continue
            stamp = service.now()
            claimed = await db.scalar(
                update(ApprovalRequest)
                .where(
                    ApprovalRequest.id == row.id,
                    ApprovalRequest.status == "pending",
                    ApprovalRequest.expires_at > stamp,
                    ApprovalRequest.expiring_notified_at.is_(None),
                )
                .values(expiring_notified_at=stamp)
                .returning(ApprovalRequest.id)
                .execution_options(synchronize_session=False)
            )
            if claimed is None:
                continue
            await notify(
                db,
                kind="approval.expiring",
                recipients=(
                    await registrations.deciders(db, row)
                    if row.kind in ("registration", "skill_intake_review")
                    else [row.decider_user_id]
                ),
                tenant_id=row.tenant_id,
                org_id=row.org_id,
                target=Target("approval_request", row.id, row.agent_name),
                payload={"source": row.source},
                link=INBOX_LINK,
            )
            await db.commit()
            sent += 1
    return sent


async def sweep() -> dict[str, int]:
    """The leader's minute job: notices first, then expiries."""
    from app.approvals.room_questions import expire_due_questions

    return {
        "notified": await notify_expiring(),
        "expired": await expire_due(),
        "questions_expired": await expire_due_questions(),
    }


__all__ = [
    "EXPIRED_MESSAGE",
    "InboxError",
    "close",
    "decide",
    "expire_due",
    "notify_expiring",
    "sweep",
]
