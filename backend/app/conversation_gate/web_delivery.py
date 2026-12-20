"""Recheck changed text before worker claim, recovery or dispatch."""

from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.conversation_gate.admission_versions import recheck_detector_version
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy, current_web_ingress_policy
from app.conversation_gate.web_changes import delivery_digest, steer_value
from app.database import is_postgres, metadata_sessions, session_org, session_tenant, tenant_session
from app.feature_settings import CHAT_STEER, effective_setting
from app.guardrails.pinning import admission_policy_for_run
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.web_change_receipt import WebChangeReceipt
from app.services.ag_ui_request_digest import ag_ui_request_digest


async def _verified(
    db: AsyncSession,
    ctx: OrgContext,
    cid: UUID,
    key: UUID | None,
    value: object,
    original: GatePolicy | None,
    *,
    retry: bool = False,
) -> WebChangeReceipt:
    if not settings.conversation_gate_web_enabled:
        raise GateRejected(GateReason.ROLLOUT_PAUSED)
    if not original or key is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    stmt = select(WebChangeReceipt).where(
        WebChangeReceipt.conversation_id == cid,
        WebChangeReceipt.action_id == key,
        private_scope_predicate(WebChangeReceipt, ctx),
    )
    postgres = is_postgres(db)
    if postgres and session_org(db) is None:
        if db.bind is None or session_tenant(db) != ctx.tenant_id:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        actor, org = (
            await db.execute(
                text(
                    "SELECT nullif(current_setting('app.user_id', true), ''), "
                    "nullif(current_setting('app.org_id', true), '')"
                )
            )
        ).one()
        if actor not in (None, str(ctx.user_id)) or org not in (None, str(ctx.org_id)):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        async with tenant_session(ctx, maker=metadata_sessions(db.bind.engine)) as reader:
            receipt = await reader.scalar(stmt)
    else:
        receipt = await db.scalar(stmt)
    if not receipt:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if delivery_digest(receipt, value) != receipt.value_digest:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if retry:
        return receipt
    current = await current_web_ingress_policy(db, ctx.tenant_id)
    if (
        current.version != receipt.policy_version
        or current.detector_version != receipt.detector_version
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    await recheck_detector_version(db, original, historical=True)
    return receipt


async def _enable_verified_claim(db: AsyncSession) -> None:
    if is_postgres(db):
        await db.execute(text("SELECT set_config('app.web_change_worker', '1', true)"))


async def verify_queue_delivery(
    db: AsyncSession,
    ctx: OrgContext,
    row: ConversationRunInput,
    original: GatePolicy | None,
    *,
    retry: bool = False,
) -> None:
    receipt = await _verified(
        db, ctx, row.conversation_id, row.web_change_id, row.input_payload, original, retry=retry
    )
    branch = await db.scalar(
        select(Conversation.active_branch_checkpoint_id).where(
            Conversation.id == row.conversation_id, private_scope_predicate(Conversation, ctx)
        )
    )
    if (
        receipt.input_id != row.id
        or receipt.operation not in ("queue_edit", "promote")
        or not receipt.revision
        or receipt.revision > row.revision
        or receipt.source_version != row.admission_policy_version
        or row.attachment_ids
        or row.checkpoint_id
        or row.image_description_admission
        or row.source != "chat"
        or (row.status == "pending" and receipt.branch_digest != ag_ui_request_digest(branch))
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if not retry and row.status == "pending":
        await _enable_verified_claim(db)


async def verify_steer_delivery(
    db: AsyncSession,
    ctx: OrgContext,
    conversation: Conversation,
    run: ConversationRun,
    row: ConversationRunSteer,
) -> None:
    if (
        not settings.chat_steer_enabled
        or (await effective_setting(db, CHAT_STEER, ctx)).value is not True
    ):
        raise GateRejected(GateReason.ROLLOUT_PAUSED)
    original = admission_policy_for_run(run.metadata_json, ctx.tenant_id)
    source = None
    child = row.source == "parent_instruction"
    if child:
        from app.conversation_gate.web_work import parent_policy

        source = await parent_policy(
            db,
            ctx,
            conversation,
            run,
            job_id=row.sender_task_id,
            parent_id=row.sender_conversation_id,
            parent_run_id=row.sender_run_id,
        )
    if original is None:
        current = await current_web_ingress_policy(db, ctx.tenant_id)
        if child or current.mode == "off":
            original = current
    receipt = await _verified(
        db, ctx, conversation.id, row.web_change_id, steer_value(row), original
    )
    if child and receipt.source_version != (source.version if source else None):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if (
        receipt.steer_id != row.id
        or receipt.operation not in ("steer", "apply")
        or row.source not in ("user_steer", "parent_instruction")
        or row.attachment_ids
        or row.resource_context
        or row.run_id != run.id
        or not original
        or receipt.target_version != original.version
        or receipt.branch_digest != ag_ui_request_digest(row.source_branch_checkpoint_id)
        or row.source_branch_checkpoint_id != conversation.active_branch_checkpoint_id
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if receipt.target_run_id != run.id:
        from app.services.conversation_run_steers import _resumed_from

        if not receipt.target_run_id or not await _resumed_from(db, run.id, receipt.target_run_id):
            raise GateRejected(GateReason.INVALID_ADMISSION)
    if row.delivery_started_at is None:
        await _enable_verified_claim(db)
