from datetime import timedelta
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.moldy_access import DRAFT, observe
from app.authz.conversation_agent_checks import require_agent_run
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.private_actor import require_private_actor
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.config import settings
from app.error_codes import conversation_not_found
from app.exceptions import ForbiddenError, ValidationError
from app.models.moldy import MoldyProfile, MoldyRequest
from app.models.moldy_access import AccessPreference, AccessSession
from app.schemas.moldy import (
    AccessPreview,
    AccessPreviewRequest,
    AccessResult,
    AccessScope,
    AccessUpdate,
    Address,
)
from app.services import audit_service
from app.services import moldy_access_state as state
from app.services.ag_ui_request_digest import ag_ui_request_digest as digest
from app.services.moldy_context import resolve_main_target, stale_context
from app.services.moldy_models import check_model
from app.services.moldy_sessions import address_for, owner, profile_for

PREVIEW_TTL = timedelta(minutes=5)
GRANT_TTL = timedelta(minutes=30)


async def locked_main(
    db: AsyncSession,
    ctx: OrgContext,
    authz: AuthzService,
    data: AccessScope,
) -> tuple[MoldyProfile, Address]:
    await require_private_actor(db, ctx)
    current = await profile_for(db, ctx)
    if not current or current.main_conversation_id != data.main.main_conversation_id:
        raise conversation_not_found()
    await require_agent_run(ctx, current.agent_id, authz=authz)
    await acquire_execution_proof(db, ctx, root_agent_id=current.agent_id)
    profile = await profile_for(db, ctx, lock=True)
    if not profile or profile.main_conversation_id != data.main.main_conversation_id:
        raise conversation_not_found()
    await acquire_execution_proof(db, ctx, conversation_ids=(data.conversation_id,))
    if not await resolve_main_target(db, ctx, data.conversation_id, data.main, lock=True):
        raise stale_context()
    return profile, await address_for(db, ctx, profile)


async def revoke(
    db: AsyncSession,
    ctx: OrgContext,
    pref: AccessPreference,
    login_id: UUID | None = None,
    *,
    except_id: UUID | None = None,
) -> None:
    statement = update(AccessSession).where(
        private_scope_predicate(AccessSession, ctx),
        AccessSession.preference_id == pref.id,
        AccessSession.revoked_at.is_(None),
    )
    if login_id is not None:
        statement = statement.where(AccessSession.login_id == login_id)
    if except_id:
        statement = statement.where(AccessSession.id != except_id)
    await db.execute(
        statement.values(revoked_at=state.now()).execution_options(synchronize_session=False)
    )


async def revoke_all(db: AsyncSession, ctx: OrgContext, profile: MoldyProfile) -> None:
    pref = await state.preference(db, ctx, profile, lock=True)
    if pref:
        await revoke(db, ctx, pref)
        pref.version += 1
        await db.flush()


def can_confirm(current: state.Snapshot, actions: list[str]) -> state.Login:
    if actions != [DRAFT]:
        raise ValidationError("ACCESS_INVALID", "허용할 작업을 다시 선택해 주세요.")
    if not current.policy.valid:
        raise state.unavailable()
    option = current.view.options["full"]
    if not current.login or not option.enabled or current.grant:
        if option.reason == "busy":
            raise state.changed()
        observe("denied", "full")
        raise ForbiddenError("ACCESS_RESTRICTED", "지금은 전체 액세스를 허용할 수 없어요.")
    return current.login


async def preview(
    db: AsyncSession,
    ctx: OrgContext,
    authz: AuthzService,
    login_id: UUID | None,
    data: AccessPreviewRequest,
) -> AccessPreview:
    profile, address = await locked_main(db, ctx, authz, data)
    current = await state.snapshot(
        db, ctx, profile, address, login_id, lock=True, create=True, check_busy=True
    )
    current.check(data.expected_revision)
    login = can_confirm(current, data.action_ids)
    await check_model(db, ctx, profile.id)
    if not current.preference:
        raise stale_context()
    at = state.now()
    until = min(login.expires, at + GRANT_TTL)
    row = AccessSession(
        **owner(ctx),
        preference_id=current.preference.id,
        login_id=login.id,
        login_epoch=login.epoch,
        context_revision=data.main.context_revision,
        revision=data.expected_revision,
        policy_digest=current.policy.digest,
        scope_digest=current.policy.scope,
        action_id=DRAFT,
        preview_expires_at=min(login.expires, at + PREVIEW_TTL),
        expires_at=until,
    )
    db.add(row)
    await db.flush()
    result = AccessPreview(
        preview_id=row.id,
        action_ids=data.action_ids,
        preview_expires_at=row.preview_expires_at,
        expires_at=until,
        revision=data.expected_revision,
    )
    await db.commit()
    observe("preview", "full")
    return result


async def confirm(
    db: AsyncSession,
    ctx: OrgContext,
    current: state.Snapshot,
    pref: AccessPreference,
    data: AccessUpdate,
) -> None:
    login = can_confirm(current, data.action_ids)
    item = await db.scalar(
        select(AccessSession)
        .where(
            private_scope_predicate(AccessSession, ctx),
            AccessSession.id == data.preview_id,
            AccessSession.preference_id == pref.id,
            AccessSession.login_id == login.id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not item:
        raise conversation_not_found()
    if (
        item.confirmed_at
        or item.revoked_at
        or item.revision != data.expected_revision
        or item.context_revision != data.main.context_revision
        or item.login_epoch != login.epoch
        or item.scope_digest != current.policy.scope
        or item.policy_digest != current.policy.digest
        or item.action_id != DRAFT
    ):
        raise state.changed()
    await revoke(db, ctx, pref, login.id, except_id=item.id)
    at = state.now()
    if state.utc(item.preview_expires_at) <= at or login.expires <= at:
        raise state.changed(expired=True)
    item.confirmed_at = at
    item.expires_at = min(at + GRANT_TTL, login.expires)


async def change(
    db: AsyncSession,
    ctx: OrgContext,
    authz: AuthzService,
    login_id: UUID | None,
    data: AccessUpdate,
) -> AccessResult:
    profile, address = await locked_main(db, ctx, authz, data)
    current = await state.snapshot(
        db, ctx, profile, address, login_id, lock=True, create=True, check_busy=True
    )
    pref = current.preference
    if not pref:
        raise stale_context()
    signature = digest(
        [
            data.model_dump(mode="json"),
            str(login_id),
            current.login.epoch if current.login else None,
        ]
    )
    prior = await db.scalar(
        select(MoldyRequest).where(
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.operation == "access",
            MoldyRequest.request_id == data.request_id,
        )
    )
    if prior:
        if prior.request_hash != signature or prior.target_id != pref.id:
            raise state.changed()
        observe("duplicate", data.mode)
        return AccessResult(request_id=data.request_id, access=current.view)
    current.check(data.expected_revision)
    if data.mode != "read_only" and not current.policy.valid:
        raise state.unavailable()
    if data.mode == "full":
        await check_model(db, ctx, profile.id)
        await confirm(db, ctx, current, pref, data)
    else:
        if (
            data.mode == "standard"
            and pref.preferred == "read_only"
            and not settings.moldy_access_ui_enabled
        ):
            raise ForbiddenError("ACCESS_RESTRICTED", "읽기 전용 설정을 유지해 주세요.")
        if data.mode == "read_only":
            await revoke(db, ctx, pref)
            pref.read_epoch += 1
        elif login_id:
            await revoke(db, ctx, pref, login_id)
        pref.preferred = data.mode
    pref.version += 1
    db.add(
        MoldyRequest(
            **owner(ctx),
            operation="access",
            request_id=data.request_id,
            request_hash=signature,
            target_id=pref.id,
            main_generation=profile.main_generation,
        )
    )
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=ctx.user_id,
        owner_user_id=ctx.user_id,
        tenant_id=ctx.tenant_id,
        org_id=ctx.org_id,
        action="moldy.access_changed",
        target_type="conversation",
        target_id=data.conversation_id,
        outcome="success",
        reason_code=data.mode,
        request_id_override=str(data.request_id),
    )
    await db.flush()
    after = await state.snapshot(db, ctx, profile, address, login_id, check_busy=True)
    if after.view.effective != data.mode:
        raise state.changed()
    await db.commit()
    observe("changed", data.mode)
    return AccessResult(request_id=data.request_id, access=after.view)
