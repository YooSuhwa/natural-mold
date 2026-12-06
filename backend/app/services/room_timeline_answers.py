"""Project the native issuer's checked answer controls onto its matching private detail."""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, lazyload

from app.authz.org_context import OrgContext
from app.authz.room_work_audience import RoomWaitAudience
from app.conversation_gate.room_question_fields import MAX_OPTION_CHARS, MAX_QUESTION_CHARS
from app.conversation_gate.room_text import room_text_commands_available
from app.exceptions import AppError
from app.models.approval_request import ApprovalRequest
from app.schemas.room_timeline import (
    RoomTimelineAnswer,
    RoomTimelineApproval,
    RoomTimelineChoice,
    RoomTimelineConnectionAnswer,
    RoomTimelineMultipleOptionsAnswer,
    RoomTimelineOptionAnswer,
    RoomTimelineTextAnswer,
)
from app.services.room_answer_source import RoomAnswerSlot, read_room_answer_slot
from app.services.room_timeline_scope import RoomTimelineScope


def _display(slot: RoomAnswerSlot) -> RoomTimelineAnswer | None:
    if slot.kind == "connection":
        if slot.attempt is None:
            return None
        return RoomTimelineConnectionAnswer(
            answer_token=slot.token, attempt=slot.attempt, actions=["retry", "skip", "cancel"]
        )
    # Checked replacement text can be longer than the original bounded input.
    if not slot.prompt or len(slot.prompt) > MAX_QUESTION_CHARS:
        return None
    if slot.kind == "text":
        return RoomTimelineTextAnswer(prompt=slot.prompt, answer_token=slot.token)
    if any(len(label) > MAX_OPTION_CHARS for _, label in slot.options):
        return None
    choices = [RoomTimelineChoice(index=i, label=label) for i, label in slot.options]
    if slot.kind == "options" and slot.selection_range:
        minimum, maximum = slot.selection_range
        return RoomTimelineMultipleOptionsAnswer(
            prompt=slot.prompt,
            options=choices,
            answer_token=slot.token,
            min_selections=minimum,
            max_selections=maximum,
        )
    return RoomTimelineOptionAnswer(
        prompt=slot.prompt,
        options=choices,
        answer_token=slot.token,
        allows_custom_text=True if slot.custom_text else None,
    )


@dataclass(frozen=True, slots=True)
class WaitControls:
    can_decide: Literal[True] | None = None
    answer: RoomTimelineAnswer | None = None
    approval: RoomTimelineApproval | None = None


async def pending_wait_controls(
    db: AsyncSession,
    actor: OrgContext,
    scope: RoomTimelineScope,
    target: RoomWaitAudience,
) -> WaitControls:
    scope.require_actor(actor)
    if (
        scope.assignment_id not in (None, target.assignment_id)
        or scope.archived
        or not room_text_commands_available()
    ):
        return WaitControls()
    detail = scope.assignment_id is not None
    try:
        if target.kind == "approval":
            from app.approvals.room_visibility import pending_room_approval_tool

            approval = await db.scalar(
                select(ApprovalRequest)
                .where(
                    ApprovalRequest.id == target.wait_id,
                    ApprovalRequest.tenant_id == actor.tenant_id,
                    ApprovalRequest.org_id == actor.org_id,
                    ApprovalRequest.room_assignment_id == target.assignment_id,
                    ApprovalRequest.requester_user_id == actor.user_id,
                    ApprovalRequest.decider_user_id == actor.user_id,
                    ApprovalRequest.subject_user_id == actor.user_id,
                    ApprovalRequest.kind == "tool",
                    ApprovalRequest.source == "room",
                    ApprovalRequest.status == "pending",
                )
                .options(
                    lazyload("*"), defer(ApprovalRequest.room_resume_encrypted, raiseload=True)
                )
                .execution_options(populate_existing=True)
            )
            if approval is not None:
                from app.approvals.room_native_peer import pending_peer_review

                peer = await pending_peer_review(db, actor, approval, scope.authz)
                if peer is not None:
                    return WaitControls(
                        can_decide=True,
                        approval=RoomTimelineApproval(
                            approval_id=target.wait_id, tool="ask_room_agent", peer=peer
                        )
                        if detail
                        else None,
                    )
            tool = (
                await pending_room_approval_tool(db, approval, actor, authz=scope.authz)
                if approval is not None
                else None
            )
            if tool is None:
                return WaitControls()
            return WaitControls(
                can_decide=True,
                approval=RoomTimelineApproval(approval_id=target.wait_id, tool=tool)
                if detail
                else None,
            )
        slot = await read_room_answer_slot(
            db,
            actor,
            room_id=scope.room_id,
            assignment_id=target.assignment_id,
            wait_id=target.wait_id,
            authz=scope.authz,
        )
    except AppError as error:
        if error.status in (403, 404, 409, 422):
            return WaitControls()
        raise
    if (target.kind == "connection") != (slot.kind == "connection"):
        return WaitControls()
    # Render synchronously after the issuer checks the current checkpoint and labels.
    answer = _display(slot)
    if answer is None:
        return WaitControls()
    return WaitControls(can_decide=True, answer=answer if detail else None)
