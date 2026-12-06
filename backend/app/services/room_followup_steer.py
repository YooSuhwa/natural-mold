"""Bind a Room follow-up to the physical run that can receive it at its next model call."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, load_only

from app.agent_runtime.memory_paths import origin_run
from app.authz.org_context import OrgContext
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.conversation_gate.room_text import read_room_text_policy, room_text_commands_available
from app.conversation_runs.room_controls import supports_room_controls
from app.feature_settings import CHAT_STEER, effective_setting
from app.guardrails.pinning import admission_policy_for_input, admission_policy_for_run
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.room_followup_runtime import running_followup_handler
from app.services.run_feature_settings import run_feature

if TYPE_CHECKING:
    from app.models.room_supplement import RoomSupplement


@dataclass(frozen=True, slots=True)
class RoomSteerTarget:
    placement: Literal["running", "held"]
    source_run_id: UUID
    source_input_id: UUID
    branch_checkpoint_id: str | None = None
    interrupt_set_digest: str | None = None

    def supplement_fields(self) -> dict[str, object]:
        return {
            "source_run_id": self.source_run_id,
            "source_input_id": self.source_input_id,
            "branch_checkpoint_id": self.branch_checkpoint_id,
            "interrupt_set_digest": self.interrupt_set_digest,
        }

    def scope_fields(self) -> dict[str, str | None]:
        return {
            "followup_placement": self.placement,
            "followup_target_digest": steer_target_digest(self),
        }


def steer_target_digest(target: RoomSteerTarget | RoomSupplement) -> str | None:
    """Hash only stable routing facts. The Room text HMAC authenticates this digest."""
    if target.placement not in {"running", "held"}:
        return None
    return ag_ui_request_digest(
        {
            "placement": target.placement,
            "source_run": str(target.source_run_id),
            "source_input": str(target.source_input_id),
            "selected_branch": target.branch_checkpoint_id,
            "interrupt_set": target.interrupt_set_digest,
        }
    )


async def room_steer_target(
    db: AsyncSession,
    actor: OrgContext,
    assignment: RoomAssignment,
    *,
    authz: AuthzService | None = None,
    lock: bool = False,
) -> RoomSteerTarget | None:
    """Read before inspection, then repeat under the Room command lock at admission."""
    if (
        not room_text_commands_available()
        or not assignment.is_current
        or assignment.hold_reason is not None
        or assignment.binding_id is None
        or (assignment.tenant_id, assignment.org_id) != (actor.tenant_id, actor.org_id)
    ):
        return None
    running = assignment.status == "running" and assignment.wait_reason is None
    held = assignment.status == "waiting" and assignment.wait_reason in {
        "approval",
        "question",
        "connection",
    }
    if not running and not held:
        return None
    if (await effective_setting(db, CHAT_STEER, actor)).value is not True:
        return None

    link = RoomAssignmentRun
    newer = aliased(link)
    run, queued = ConversationRun, ConversationRunInput
    query = (
        select(run, queued)
        .select_from(link)
        .join(run, run.id == link.run_id)
        .join(queued, queued.id == link.input_id)
        .join(Agent, Agent.id == run.agent_id)
        .where(
            link.tenant_id == actor.tenant_id,
            link.org_id == actor.org_id,
            link.room_id == assignment.room_id,
            link.request_id == assignment.request_id,
            link.task_id == assignment.task_id,
            link.assignment_id == assignment.id,
            link.binding_id == assignment.binding_id,
            link.stop_code.is_(None),
            run.user_id == actor.user_id,
            run.agent_id == assignment.agent_id,
            run.conversation_id == link.conversation_id,
            run.run_source == "CHAT",
            run.cancel_requested_at.is_(None),
            run.status == ("running" if running else "interrupted"),
            run.is_active.is_(running),
            queued.agent_id == assignment.agent_id,
            queued.conversation_id == link.conversation_id,
            queued.user_id == actor.user_id,
            queued.run_id == link.run_id,
            queued.status == "claimed",
            Agent.runtime_profile == "standard",
            ~select(newer.id)
            .where(
                newer.assignment_id == link.assignment_id,
                newer.request_run_number > link.request_run_number,
            )
            .exists(),
        )
        .options(
            load_only(
                queued.id,
                queued.user_id,
                queued.admission_policy_snapshot,
                queued.admission_policy_version,
                queued.admission_detector_version,
                queued.admission_inspection_status,
            )
        )
        .execution_options(populate_existing=True)
    )
    if lock:
        # Terminal observation holds the physical run before the assignment. A racing terminal
        # transaction wins instead of creating a cycle with a command holding the Room prefix.
        query = query.with_for_update(of=run, skip_locked=True)
    pair = (await db.execute(query)).tuples().one_or_none()
    if pair is None:
        return None
    current, row = pair
    if run_feature(current, CHAT_STEER) is not True or not running_followup_handler(current):
        return None
    policy = admission_policy_for_input(row, actor)
    if (
        policy is None
        or policy.surface != "room_text"
        or policy != admission_policy_for_run(current.metadata_json, actor.tenant_id)
        or policy != await read_room_text_policy(db, actor.tenant_id)
    ):
        return None
    origin = await origin_run(db, current)
    if (
        origin is None
        or origin.run_source != "CHAT"
        or origin.user_id != actor.user_id
        or origin.conversation_id != current.conversation_id
        or origin.source not in {"chat", "start", "edit", "regenerate"}
    ):
        return None
    if running:
        context = await room_context_for_run(
            db,
            current.id,
            actor=actor,
            conversation_id=current.conversation_id,
            input_id=row.id,
            authz=authz,
        )
        if not supports_room_controls(context.control_version):
            return None
        return RoomSteerTarget("running", current.id, row.id)

    from app.services.room_followup_held import held_followup_pin

    pin = await held_followup_pin(db, actor, assignment, current, authz=authz)
    if pin is None or pin.source_run_id != current.id:
        return None
    return RoomSteerTarget(
        "held", current.id, row.id, pin.branch_checkpoint_id, pin.interrupt_set_digest
    )
