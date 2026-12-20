from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.moldy_access import DRAFT, observe, require_action
from app.approvals.service import args_digest
from app.chat_recovery.fence import RunFence, authorize_boundary, lock_run_fence
from app.chat_recovery.receipts import ToolDispatch
from app.error_codes import conversation_not_found
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.schemas.moldy import MainContext
from app.services import moldy_access_run as access
from app.services import moldy_access_state as state
from app.services.moldy_context import resolve_main_target
from app.services.moldy_drafts import store_locked
from app.services.moldy_models import check_model


async def approved(db: AsyncSession, run: ConversationRun, text: str) -> bool:
    if run.source != "resume" or not run.parent_run_id:
        return False
    rows = await db.scalars(
        select(ApprovalRequest).where(
            ApprovalRequest.tenant_id == run.tenant_id,
            ApprovalRequest.org_id == run.org_id,
            ApprovalRequest.conversation_id == run.conversation_id,
            ApprovalRequest.run_id == run.parent_run_id,
            ApprovalRequest.resumed_run_id == run.id,
            ApprovalRequest.decider_user_id == run.user_id,
            ApprovalRequest.decided_by == run.user_id,
            ApprovalRequest.status == "approved",
            ApprovalRequest.args_digest
            == args_digest({"action_requests": [{"name": DRAFT, "args": {"text": text}}]}),
        )
    )
    return any(row.decisions == ["approve"] and row.decision_no == 1 for row in rows)


async def _allowed(
    db: AsyncSession, fence: RunFence, run: ConversationRun, text: str
) -> access.Live:
    current = await access.live(db, fence.tenant, run, lock=True, draft=True)
    require_action(current.mode, "save_draft")
    row, policy = current.accepted, current.policy
    if not (
        policy and row and row.policy_digest == policy.digest and row.scope_digest == policy.scope
    ):
        raise state.changed()
    decision = policy.decision.for_mode(current.mode).for_arguments({"text": text})
    if decision == "hidden" or decision != "auto" and not await approved(db, run, text):
        raise state.changed()
    return current


async def save_copy(
    db: AsyncSession,
    fence: RunFence,
    call: ToolDispatch,
    text: str,
) -> UUID:
    if (
        call.tool_name != DRAFT
        or call.invocation_id
        or call.read_only
        or not fence.main_draft
        or not fence.main_tool_owner
        or fence.contract_version != 1
    ):
        raise conversation_not_found()
    ctx = fence.tenant
    await authorize_boundary(db, fence, "send")
    run = await db.get(ConversationRun, fence.run_id)
    if (
        not run
        or run.agent_id != fence.main_tool_owner
        or run.run_source != "CHAT"
        or run.source not in ("chat", "resume")
    ):
        raise conversation_not_found()
    marker = (run.metadata_json or {}).get("moldy_platform_read")
    target = await resolve_main_target(
        db, ctx, run.conversation_id, MainContext.model_validate(marker)
    )
    if not target:
        raise conversation_not_found()
    await check_model(db, ctx, target.profile_id)
    current = await _allowed(db, fence, run, text)
    run = await lock_run_fence(db, fence)
    receipt = await db.get(ConversationRunToolReceipt, (run.id, call.storage_id))
    if not (
        receipt
        and receipt.status == "started"
        and receipt.owner_generation == fence.generation
        and receipt.tool_name == DRAFT
        and receipt.arguments_sha256 == call.arguments_sha256
        and current.pref
        and current.accepted
    ):
        raise state.changed()
    result = await store_locked(db, ctx, current.pref, current.accepted.input_id, text)
    await _allowed(db, fence, run, text)
    await db.commit()
    observe("saved", current.mode)
    return result
