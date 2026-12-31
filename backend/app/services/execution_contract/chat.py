"""UI chat adapter. The existing inbox comparison and approval claim run first-class."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_input_scope import owned_input_predicate
from app.authz.execution_mode import bind_org, enroll_new_chat, require_enabled
from app.authz.org_context import OrgContext
from app.authz.organization_execution_proof import live_proof
from app.config import settings
from app.conversation_runs.automatic import INBOX_SOURCE_KEY
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.execution_contract import Continuation, ExecutionRequest
from app.models.tool_connection_wait import ToolConnectionWait

from .admission import Resume, accept, bind_participant, request_for_run, validate_origin, wait_for
from .identity import ContractError, Origin, Scope, digest, fingerprints

logger = logging.getLogger(__name__)


_connection = ContextVar[tuple[UUID, UUID] | None]("server_connection", default=None)


@contextmanager
def continuing_connection(wait_id: UUID, lease: UUID) -> Iterator[None]:
    token = _connection.set((wait_id, lease))
    try:
        yield
    finally:
        _connection.reset(token)


async def _resume(
    db: AsyncSession, request: ExecutionRequest, parent: UUID, decision: str
) -> Resume:
    from app.team.parking import permitted_parent

    claim = _connection.get()
    team_parent = permitted_parent.get()
    if team_parent is not None:
        if team_parent != parent or claim is not None:
            raise ContractError("stale")
        return Resume("team_reply", parent, (decision,), request.revision, str(parent))
    if claim is None:
        return Resume("approval", parent, (decision,), request.revision, str(parent))
    wait_id, lease = claim
    wait = await db.scalar(
        select(ToolConnectionWait)
        .filter_by(
            id=wait_id,
            tenant_id=request.tenant_id,
            org_id=request.org_id,
            user_id=request.caller_user_id,
            conversation_id=request.conversation_id,
            target_kind="checkpoint",
            status="continuing",
            source_run_id=parent,
            lease_token=lease,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    pending = await db.scalar(
        select(Continuation)
        .filter_by(
            request_id=request.request_id,
            target_run_id=parent,
            wait_kind="approval",
            wait_ref=str(parent),
            decision_ref=decision,
            consumed_at=None,
        )
        .with_for_update()
    )
    if not wait or not pending or pending.input_revision != request.revision:
        raise ContractError("stale")
    pending.wait_kind = "connection"
    pending.wait_ref = str(wait_id)
    await db.flush()
    return Resume("connection", parent, (decision,), request.revision, str(wait_id))


def _observe(db: AsyncSession, origin: Origin) -> None:
    from app.authz.execution_lock_cursor import ExecutionProofError

    proof = live_proof(db)
    candidate = "denied"
    if proof:
        try:
            validate_origin(db, origin, proof)
        except (ContractError, ExecutionProofError):
            pass
        else:
            candidate = (
                "accepted"
                if settings.execution_contract_worker_version == 1
                and not settings.execution_contract_stopped
                else "held"
            )
    logger.info(
        "execution_contract observe route=%s native=accepted candidate=%s", origin.kind, candidate
    )


def pinned(run: ConversationRun) -> bool:
    return run.execution_contract_version is not None


async def enqueue(
    db: AsyncSession,
    item: ConversationRunInput,
    ctx: OrgContext,
    *,
    edit: bool = False,
    returning: bool = False,
) -> None:
    if returning:
        from app.services.moldy_results import verify_admission

        if edit or item.status != "pending" or item.run_id or item.source != "subagent_result":
            raise ContractError("scope_mismatch")
        await verify_admission(db, ctx, item)
    if (not returning and item.source != "chat") or (
        not item.execution_request_id and not await enroll_new_chat(db, ctx)
    ):
        return
    conv = await db.get(Conversation, item.conversation_id)
    if not conv:
        return
    if conv.source != "ui":
        from app.services.moldy_context import is_main_execution

        if conv.source != "draft" or not await is_main_execution(db, ctx, conv.id):
            return
    proof = live_proof(db)
    if not item.execution_request_id and settings.execution_contract_mode == "observe":
        _observe(
            db,
            Origin(
                Scope(ctx.tenant_id, ctx.org_id),
                "chat",
                item.user_id,
                conv.id,
                str(item.id),
                item.revision,
            ),
        )
        return
    require_enabled(ctx.tenant_id, ctx.org_id)
    if not proof or item.user_id != ctx.user_id:
        raise HTTPException(404, "대화를 찾을 수 없습니다.")
    await bind_org(db, ctx.tenant_id, ctx.org_id)
    if edit and item.execution_request_id:
        await close_input(db, item, ctx, "superseded")
    origin = Origin(
        Scope(ctx.tenant_id, ctx.org_id), "chat", ctx.user_id, conv.id, str(item.id), item.revision
    )
    try:
        result = await accept(
            db,
            origin,
            proof,
            fingerprints(
                [item.input_payload, item.attachment_ids, item.checkpoint_id, item.source]
            ),
            config_digest=conv.runtime_policy_hash or digest(conv.runtime_policy_version),
            input_id=item.id,
        )
    except ContractError as exc:
        raise HTTPException(409, "이미 접수한 요청과 내용이 다릅니다.") from exc
    if result.created:
        from app.services.tool_request_plan import pin_tools

        await pin_tools(db, result.request, conversation_id=conv.id if returning else None)
    item.execution_request_id = result.request_id
    await db.flush()


async def close_input(
    db: AsyncSession, item: ConversationRunInput, ctx: OrgContext, state: str
) -> None:
    if not item.execution_request_id:
        return
    await bind_org(db, ctx.tenant_id, ctx.org_id)
    row = await db.get(
        ExecutionRequest, item.execution_request_id, with_for_update=True, populate_existing=True
    )
    if not row or row.caller_user_id != ctx.user_id or row.conversation_id != item.conversation_id:
        raise HTTPException(404, "대화를 찾을 수 없습니다.")
    if row.state == "accepted" or (
        row.state == "waiting" and item.id != row.input_id and not item.run_id
    ):
        from .operations import cancel_plans

        row.state = state if not row.root_run_id else "canceled"
        await cancel_plans(db, row.request_id)
    await db.flush()


async def bind_chat(db: AsyncSession, run: ConversationRun, ctx: OrgContext) -> None:
    metadata = run.metadata_json or {}
    if run.run_source != "CHAT":
        return
    queued = metadata.get("queue_input_id")
    if queued:
        item = await db.get(ConversationRunInput, UUID(str(queued)))
        if not item or not item.execution_request_id:
            return
        require_enabled(ctx.tenant_id, ctx.org_id)
        await bind_org(db, ctx.tenant_id, ctx.org_id)
        ref = item.execution_request_id
        request = await db.get(ExecutionRequest, ref)
        if not request or item.conversation_id != run.conversation_id:
            raise ContractError("scope_mismatch")
        resume = None
        if request.input_id != item.id:
            wait = await db.scalar(
                select(ToolConnectionWait).where(
                    ToolConnectionWait.continuation_input_id == item.id,
                    ToolConnectionWait.status == "released",
                    ToolConnectionWait.conversation_id == run.conversation_id,
                )
            )
            if not wait or not wait.source_run_id:
                raise ContractError("scope_mismatch")
            resume = Resume(
                "connection", wait.source_run_id, (str(wait.id),), request.revision, str(wait.id)
            )
        await bind_participant(db, ref, run, resume_ref=resume)
        return
    if run.source == "resume":
        if not run.parent_run_id:
            return
        parent = await db.get(ConversationRun, run.parent_run_id)
        if not parent or not pinned(parent):
            return
        require_enabled(ctx.tenant_id, ctx.org_id)
        await bind_org(db, ctx.tenant_id, ctx.org_id)
        request = await request_for_run(db, parent.id)
        if not request or not run.interrupt_id:
            raise ContractError("stale")
        resume = await _resume(db, request, parent.id, run.interrupt_id)
        actor = await bind_participant(db, request.request_id, run, resume_ref=resume)
        if actor.run_id != run.id:
            raise ContractError("stale")
        return
    if not await enroll_new_chat(db, ctx):
        return
    conv = await db.get(Conversation, run.conversation_id)
    if not conv or conv.source != "ui":
        return
    if settings.execution_contract_mode == "observe":
        _observe(
            db,
            Origin(
                Scope(ctx.tenant_id, ctx.org_id),
                run.source,
                ctx.user_id,
                conv.id,
                str(metadata.get("command_id") or run.id),
            ),
        )
        return
    require_enabled(ctx.tenant_id, ctx.org_id)
    await bind_org(db, ctx.tenant_id, ctx.org_id)
    proof = live_proof(db)
    if not proof:
        raise ContractError("denied")
    origin = Origin(
        Scope(ctx.tenant_id, ctx.org_id),
        run.source,
        ctx.user_id,
        conv.id,
        str(metadata.get("command_id") or run.id),
    )
    result = await accept(
        db,
        origin,
        proof,
        fingerprints([run.source, run.input_preview, metadata.get("checkpoint_id")]),
        config_digest=run.runtime_policy_hash or digest(run.runtime_policy_version),
    )
    if result.created:
        from app.services.tool_request_plan import pin_tools

        by_itself = INBOX_SOURCE_KEY in metadata
        await pin_tools(db, result.request, conversation_id=conv.id if by_itself else None)
    await bind_participant(db, result.request_id, run)


async def link_retry(db: AsyncSession, wait: ToolConnectionWait, ctx: OrgContext) -> None:
    if (
        not wait.continuation_input_id
        or not wait.input_id
        or wait.input_id == wait.continuation_input_id
    ):
        return
    old = (
        await db.execute(
            select(
                ConversationRunInput.execution_request_id,
                ConversationRunInput.run_id,
                ConversationRunInput.conversation_id,
            ).where(
                ConversationRunInput.id == wait.input_id,
                ConversationRunInput.conversation_id == wait.conversation_id,
                owned_input_predicate(ctx),
            )
        )
    ).one_or_none()
    if not old or not old.execution_request_id:
        return
    require_enabled(ctx.tenant_id, ctx.org_id)
    await bind_org(db, ctx.tenant_id, ctx.org_id)
    new = await db.get(ConversationRunInput, wait.continuation_input_id, populate_existing=True)
    if not new or not old.run_id or new.run_id or old.conversation_id != new.conversation_id:
        raise ContractError("scope_mismatch")
    req = await request_for_run(db, old.run_id)
    if not req or req.state != "waiting" or req.request_id != old.execution_request_id:
        raise ContractError("stale")
    if new.execution_request_id:
        temporary = await db.get(ExecutionRequest, new.execution_request_id)
        if not temporary or temporary.state != "accepted":
            raise ContractError("stale")
        await db.delete(temporary)
    wait.source_run_id = old.run_id
    new.execution_request_id = req.request_id
    await wait_for(db, req, "connection", str(wait.id), str(wait.id), old.run_id)


async def expire_before_run(db: AsyncSession, item: ConversationRunInput, ctx: OrgContext) -> bool:
    """Called under the original conversation and pending input locks."""
    from datetime import UTC, datetime

    from app.authz.execution_access import utc
    from app.services.tool_connection_wait_queue import cancel_input_waits

    await bind_org(db, ctx.tenant_id, ctx.org_id)
    row = await db.get(
        ExecutionRequest, item.execution_request_id, with_for_update=True, populate_existing=True
    )
    if not row or row.caller_user_id != ctx.user_id or row.conversation_id != item.conversation_id:
        raise HTTPException(404, "대화를 찾을 수 없습니다.")
    if utc(row.deadline) > datetime.now(UTC):
        return False
    if row.state in {"accepted", "waiting"}:
        row.state = "expired" if not row.root_run_id else "failed"
        from .operations import cancel_plans

        await cancel_plans(db, row.request_id)
    item.status = "canceled"
    item.revision += 1
    await cancel_input_waits(db, item.id)
    await db.flush()
    return True


async def end_retry(db: AsyncSession, wait: ToolConnectionWait) -> None:
    if wait.target_kind != "retry" or not wait.source_run_id or not wait.input_id:
        return
    ref = await db.scalar(
        select(ConversationRunInput.execution_request_id).where(
            ConversationRunInput.id == wait.input_id,
            ConversationRunInput.run_id == wait.source_run_id,
        )
    )
    if not ref:
        return
    await bind_org(db, wait.tenant_id, wait.org_id)
    req = await request_for_run(db, wait.source_run_id)
    if req and req.request_id == ref and req.state == "waiting":
        from .operations import cancel_plans

        req.state = "canceled" if wait.status == "canceled" else "failed"
        await cancel_plans(db, ref)
