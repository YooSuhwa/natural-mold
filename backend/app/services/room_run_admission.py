"""Transaction-bound authority to start a physical run from one durable Room input or wait."""

from dataclasses import InitVar, dataclass
from typing import Literal
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.organization_execution_proof import ExecutionTransactionProof, execution_scope
from app.authz.room_access import room_not_found
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_wait import room_approval_decision_audited
from app.conversation_gate.room_delivery import verify_room_input
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work import RoomAssignment
from app.services.room_queue_binding import room_conversation_busy
from app.tenancy.attribution import RunAttribution

type RoomRunOperation = Literal["chat", "resume"]


class _Issuer:
    pass


_ISSUER = _Issuer()


@dataclass(frozen=True, slots=True)
class RoomRunAdmission:
    proof: ExecutionTransactionProof
    context: RoomExecutionContext
    operation: RoomRunOperation
    interrupt_id: str | None
    issuer: InitVar[_Issuer]

    def __post_init__(self, issuer: _Issuer) -> None:
        if issuer is not _ISSUER:
            raise room_not_found()

    @property
    def metadata(self) -> dict[str, JsonValue]:
        values: dict[str, JsonValue] = {"room_assignment_id": str(self.context.assignment_id)}
        if self.operation == "chat":
            values["queue_input_id"] = str(self.context.input_id)
            values["client_request_id"] = f"room:{self.context.input_id}"
        else:
            values["resumed_interrupt_ids"] = [self.interrupt_id]
        return values


async def _decided_interrupt(db: AsyncSession, context: RoomExecutionContext) -> str:
    from app.approvals.room_questions import load_room_answer
    from app.approvals.room_waits import load_room_resume

    if context.approval_id is not None and context.question_id is None:
        if not await room_approval_decision_audited(db, context):
            raise room_not_found()
        receipt = await load_room_resume(db, context.assignment_id, approval_id=context.approval_id)
    elif context.question_id is not None and context.approval_id is None:
        receipt = await load_room_answer(db, context.assignment_id, wait_id=context.question_id)
    else:
        raise room_not_found()
    if receipt is None or receipt[0].run_id != context.run_id:
        raise room_not_found()
    return receipt[0].interrupt_id


async def issue_room_run_admission(
    db: AsyncSession,
    proof: ExecutionTransactionProof,
    context: RoomExecutionContext,
    operation: RoomRunOperation,
) -> RoomRunAdmission:
    proof.require_live(db)
    proof.require_scope(execution_scope(context))
    if (
        not isinstance(context, RoomExecutionContext)
        or context.access != "execute"
        or not proof.covers_conversation(context.conversation_id)
        or context.agent_id not in proof.agent_ids
    ):
        raise room_not_found()
    slot = await db.scalar(
        select(RoomAssignment.id).where(
            RoomAssignment.id == context.assignment_id,
            RoomAssignment.binding_id == context.binding_id,
            RoomAssignment.is_current.is_(True),
            RoomAssignment.status == "running",
            RoomAssignment.wait_reason.is_(None),
            RoomAssignment.hold_reason.is_(None),
        )
    )
    if slot is None:
        raise room_not_found()

    interrupt_id = None
    if operation == "chat":
        if (
            context.input_id is None
            or context.run_id is not None
            or context.approval_id is not None
            or context.question_id is not None
            or await room_conversation_busy(db, context)
        ):
            raise room_not_found()
        row = await db.scalar(
            select(ConversationRunInput)
            .where(
                ConversationRunInput.id == context.input_id,
                ConversationRunInput.status == "pending",
                ConversationRunInput.run_id.is_(None),
            )
            .execution_options(populate_existing=True)
        )
        if row is None:
            raise room_not_found()
        await verify_room_input(db, context, row)
    elif operation == "resume" and context.run_id is not None:
        interrupt_id = await _decided_interrupt(db, context)
    else:
        raise room_not_found()
    return RoomRunAdmission(proof, context, operation, interrupt_id, _ISSUER)


def require_room_run_admission(
    admission: RoomRunAdmission | None,
    proof: ExecutionTransactionProof,
    context: OrgContext,
    *,
    conversation_id: UUID,
    agent_id: UUID,
    source: str,
    parent_run_id: UUID | None,
    interrupt_id: str | None,
    input_preview: str | None,
    metadata: dict[str, JsonValue] | None,
    allow_legacy_resume: bool,
    attribution: RunAttribution | None,
) -> None:
    if (
        not isinstance(admission, RoomRunAdmission)
        or not isinstance(context, RoomExecutionContext)
        or admission.proof is not proof
        or admission.context != context
        or (conversation_id, agent_id) != (context.conversation_id, context.agent_id)
        or (source, parent_run_id, interrupt_id)
        != (admission.operation, context.run_id, admission.interrupt_id)
        or input_preview is not None
        or metadata != admission.metadata
        or allow_legacy_resume
        or attribution
        != RunAttribution(
            org_id=context.org_id,
            tenant_id=context.tenant_id,
            run_source=context.attribution_source,
            invoker_type=context.invoker,
            caller_user_id=context.user_id,
            actor_agent_id=context.agent_id,
            resource_owner_user_id=context.agent_owner_user_id,
            on_behalf_of_user_id=context.credential_subject_user_id,
            credential_subject_user_id=context.credential_subject_user_id,
        )
    ):
        raise room_not_found()
