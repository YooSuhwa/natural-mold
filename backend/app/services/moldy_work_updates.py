"""Route a main work change through the existing protected instruction transaction."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.conversation_gate.web_changes import Change, Replay, WorkAddress, prepare_change
from app.error_codes import conversation_not_found
from app.exceptions import ConflictError
from app.feature_settings import CHAT_STEER, MOLDY_MAIN, effective_setting
from app.models.moldy import MoldyRequest, MoldyWork
from app.models.web_change_receipt import WebChangeReceipt
from app.schemas.moldy import WorkAction, WorkView
from app.services.ag_ui_request_digest import ReceiptDigests, ag_ui_request_digest, receipt_digests
from app.services.conversation_run_steers import accept_checked_steer
from app.services.moldy_context import resolve_main_target
from app.services.moldy_sessions import address_for, owner, profile_for
from app.services.moldy_tasks import instruction, work_detail
from app.services.moldy_work_target import (
    WorkTarget,
    changed,
    resolve_work_target,
    retired_work_receipt,
)


async def enabled(db: AsyncSession, ctx: OrgContext) -> bool:
    from app.services.independent_jobs import jobs_allowed

    return bool(
        settings.conversation_gate_web_enabled
        and settings.chat_steer_enabled
        and settings.inbox_agent_sources_enabled
        and settings.independent_chat_jobs_enabled
        and (await effective_setting(db, MOLDY_MAIN, ctx)).value is True
        and (await effective_setting(db, CHAT_STEER, ctx)).value is True
        and await jobs_allowed(db, ctx, user_started=True)
    )


def binding(target: WorkTarget, data: WorkAction) -> WorkAddress:
    return WorkAddress(
        **data.main.model_dump(),
        work_id=target.work_id,
        step_id=target.step_id,
        revision=target.revision,
        instruction_revision=target.instruction_revision,
        parent_conversation_id=target.parent_conversation_id,
        parent_run_id=target.parent_run_id,
        job_id=target.job_id,
    )


async def input_text(db: AsyncSession, ctx: OrgContext, cid: UUID, data: WorkAction) -> str:
    from app.services.independent_jobs import owned_run

    if data.change_text:
        return data.change_text
    if not data.input_ref:
        raise changed()
    run = await owned_run(db, cid, data.input_ref.run_id, ctx)
    saved = await instruction(db, ctx, run)
    if saved.source != data.input_ref.input_id or saved.revision != data.input_ref.revision:
        raise changed()
    return saved.text


async def replay(
    db: AsyncSession, ctx: OrgContext, work_id: UUID, data: WorkAction, signatures: ReceiptDigests
) -> WorkView | None:
    prior = await db.scalar(
        select(MoldyRequest).where(
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.operation == "task.update",
            MoldyRequest.request_id == data.action_id,
        )
    )
    if not prior:
        return None
    if (
        prior.target_id != work_id
        or prior.main_generation != data.main.main_generation
        or not prior.execution_request_id
    ):
        raise changed()
    receipt = await db.scalar(
        select(WebChangeReceipt).where(
            private_scope_predicate(WebChangeReceipt, ctx),
            WebChangeReceipt.action_id == data.action_id,
            WebChangeReceipt.steer_id == prior.execution_request_id,
            WebChangeReceipt.operation == "steer",
        )
    )
    if not receipt or prior.request_hash != signatures.select(receipt.digest_version)[1]:
        raise changed()
    view = await work_detail(db, ctx, work_id)
    return view.model_copy(update={"receipt_id": prior.execution_request_id})


async def update(db: AsyncSession, ctx: OrgContext, work_id: UUID, data: WorkAction) -> WorkView:
    from app.authz.private_actor import require_private_actor

    if data.action != "update":
        raise changed()
    await require_private_actor(db, ctx)
    if not await enabled(db, ctx):
        raise conversation_not_found()
    profile = await profile_for(db, ctx)
    if not profile:
        raise conversation_not_found()
    cid = (await address_for(db, ctx, profile)).execution_conversation_id
    if not cid:
        raise conversation_not_found()
    retired = False
    try:
        await resolve_main_target(db, ctx, cid, data.main)
    except ConflictError as exc:
        if exc.code != "MOLDY_CONTEXT_CHANGED":
            raise
        cid, accepted_request = await retired_work_receipt(
            db, ctx, data.main, "task.update", data.action_id
        )
        if accepted_request.target_id != work_id:
            raise changed() from exc
        retired = True
    text = await input_text(db, ctx, cid, data)
    signatures = receipt_digests(
        ctx.tenant_id,
        ag_ui_request_digest(
            [str(ctx.org_id), str(ctx.user_id), str(work_id), data.model_dump(mode="json"), text]
        ),
        prohibit_original=True,
    )
    if previous := await replay(db, ctx, work_id, data, signatures):
        return previous
    if retired:
        raise changed()

    from app.services.moldy_access_run import require_main_action

    await require_main_action(db, ctx, "update", lock=False)

    async def resolve(inspected: WorkTarget | None = None) -> WorkTarget:
        return await resolve_work_target(
            db,
            ctx,
            main=data.main,
            work_id=work_id,
            step_id=data.step_id,
            expected_revision=data.expected_revision,
            inspected=inspected,
        )

    async def recheck() -> WorkAddress:
        if not await enabled(db, ctx):
            raise conversation_not_found()
        if await input_text(db, ctx, cid, data) != text:
            raise changed()
        return binding(await resolve(target), data)

    try:
        target = await resolve()
        change = Change(
            "steer",
            target.conversation_id,
            data.action_id,
            run_id=target.run_id,
            work=binding(target, data),
        )
        checked = await prepare_change(db, ctx, change, text=text, lock_work=recheck)
    except ConflictError as exc:
        if exc.code == "MOLDY_WORK_CHANGED":
            await db.rollback()
            await resolve_main_target(db, ctx, cid, data.main)
            if not await enabled(db, ctx):
                raise conversation_not_found() from exc
            if previous := await replay(db, ctx, work_id, data, signatures):
                return previous
        raise
    if not checked:
        raise changed()
    if isinstance(checked, Replay):
        previous = await replay(db, ctx, work_id, data, signatures)
        if previous:
            return previous
        raise changed()
    await require_main_action(db, ctx, "update")
    steer = await accept_checked_steer(db, ctx, checked)
    work = await db.get_one(MoldyWork, work_id)
    if work.revision != target.revision or work.instruction_revision != target.instruction_revision:
        raise changed()
    work.revision += 1
    work.instruction_revision += 1
    db.add(
        MoldyRequest(
            **owner(ctx),
            operation="task.update",
            request_id=data.action_id,
            request_hash=signatures.select(None)[1],
            target_id=work_id,
            main_generation=data.main.main_generation,
            execution_request_id=steer.id,
        )
    )
    await db.flush()
    view = await work_detail(db, ctx, work_id)
    return view.model_copy(update={"receipt_id": steer.id})
