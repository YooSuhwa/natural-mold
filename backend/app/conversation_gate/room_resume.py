"""Bind a checked native continuation to the worker's exact Room input and policy."""

from __future__ import annotations

import hmac
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any
from uuid import UUID

from langgraph.types import Command
from sqlalchemy import select

from app.agent_runtime.room_runtime_identity import room_execution_identity
from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_question_fields import (
    checked_room_question_interrupt,
    room_question_runtime_enabled,
)
from app.conversation_runs.room_controls import supports_room_controls
from app.models.room_work_wait import RoomQuestionWait
from app.schemas.conversation_resume import InputRespondEntry, InputRespondParams
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.conversation_resume_validation import build_resume_payload

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.agent_runtime.runtime_config import AgentConfig
    from app.approvals.service import PendingInterrupt
    from app.models.conversation_run import ConversationRun

# A queued child is reconstructed in the claiming process. No verifier or bearer
# string is stored in the job or accepted from a browser.
_WORKER_KEY = secrets.token_bytes(32)


def _signature(context: RoomExecutionContext, policy: GatePolicy, payload: object) -> bytes:
    if (
        context.access != "execute"
        or context.run_id is None
        or context.input_id is None
        or not supports_room_controls(context.control_version)
        or context.tenant_id != policy.tenant_id
        or not room_question_runtime_enabled(policy)
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    digest = ag_ui_request_digest([room_execution_identity(context), policy.version, payload])
    return hmac.digest(_WORKER_KEY, digest.encode("ascii"), "sha256")


async def checked_question_answer(
    db: AsyncSession,
    wait: RoomQuestionWait,
    slot: PendingInterrupt,
    decision: Mapping[str, object],
    policy: GatePolicy,
    *,
    context: RoomExecutionContext | None = None,
) -> InputRespondEntry:
    from app.approvals.room_recording import product_question_value
    from app.services.room_answer_proof import verify_room_answer_decision

    if wait.kind == "peer_reply" and context is not None:
        from app.services.room_peer_reply import verified_reply_entry

        return await verified_reply_entry(db, context, wait, slot, decision)
    if wait.kind == "question" and decision.get("kind") in ("text", "option", "options"):
        native = product_question_value(slot)
        if native != await checked_room_question_interrupt(policy, native, direction="egress"):
            raise GateRejected(GateReason.INVALID_ADMISSION)
    elif wait.kind != "connection" or decision.get("kind") != "connection":
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return await verify_room_answer_decision(db, wait, slot, decision, context=context)


@dataclass(frozen=True, slots=True)
class CheckedRoomResume:
    payload: object = field(repr=False)
    signature: bytes = field(repr=False)

    @classmethod
    async def from_checkpoint(
        cls,
        db: AsyncSession,
        context: RoomExecutionContext,
        child: ConversationRun,
        parent: ConversationRun,
        slot: PendingInterrupt,
        command: Mapping[str, Any],
        policy: GatePolicy,
    ) -> CheckedRoomResume:
        from app.authz.room_execution_scope import room_execution_preflight_current

        if (
            not room_execution_preflight_current(db, context)
            or context.run_id != child.id
            or child.parent_run_id != parent.id
            or child.source != "resume"
            or child.conversation_id != context.conversation_id
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        fields = {"respond", "room_slot_digest"}
        # The worker follows the linked native receipt, independently of all supplied command keys.
        wait = await db.scalar(
            select(RoomQuestionWait).where(
                RoomQuestionWait.resumed_run_id == child.id,
                RoomQuestionWait.run_id == parent.id,
                RoomQuestionWait.assignment_id == context.assignment_id,
                RoomQuestionWait.tenant_id == context.tenant_id,
                RoomQuestionWait.org_id == context.org_id,
                RoomQuestionWait.room_id == context.room_id,
                RoomQuestionWait.request_id == context.request_id,
                RoomQuestionWait.task_id == context.task_id,
                RoomQuestionWait.target_user_id == context.user_id,
                RoomQuestionWait.conversation_id == context.conversation_id,
                RoomQuestionWait.interrupt_id == slot.interrupt_id,
                RoomQuestionWait.status == "resumed",
            )
        )
        params = InputRespondParams.model_validate(command["respond"])
        if wait is not None:
            decision = command.get("room_answer_decision")
            if set(command) != fields | {"room_answer_decision"} or not isinstance(decision, dict):
                raise GateRejected(GateReason.INVALID_ADMISSION)
            entry = await checked_question_answer(db, wait, slot, decision, policy, context=context)
            if params.responses != [entry]:
                raise GateRejected(GateReason.INVALID_ADMISSION)
        else:
            from app.approvals.room_product_tool_resume import check_tool_worker_resume

            if set(command) != fields:
                raise GateRejected(GateReason.INVALID_ADMISSION)
            await check_tool_worker_resume(db, context, child, parent, slot, params, policy)
        payload = build_resume_payload(params).input_payload
        return cls(payload, _signature(context, policy, payload))

    def configure(self, cfg: AgentConfig) -> AgentConfig:
        return replace(cfg, room_resume_signature=self.signature)


def require_room_resume(cfg: AgentConfig, run_id: str | UUID | None, payload: object) -> None:
    context = cfg.room_execution
    policy = cfg.conversation_gate
    if (
        context is None
        or policy is None
        or str(context.run_id) != str(run_id)
        or not isinstance(cfg.room_resume_signature, bytes)
        or not hmac.compare_digest(cfg.room_resume_signature, _signature(context, policy, payload))
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)


def verify_room_graph_command(
    cfg: AgentConfig, source: str, run_id: str | None, graph_input: object
) -> None:
    if not cfg.room_text_only:
        context = cfg.room_execution
        if cfg.room_resume_signature is not None or (
            context is not None and supports_room_controls(context.control_version)
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        return
    if source == "resume":
        if (
            not isinstance(graph_input, Command)
            or graph_input.graph is not None
            or graph_input.update is not None
            or graph_input.goto != ()
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        require_room_resume(cfg, run_id, graph_input.resume)
    elif isinstance(graph_input, Command):
        raise GateRejected(GateReason.INVALID_ADMISSION)
