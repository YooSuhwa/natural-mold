from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import require_agent_run
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.config import settings
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import GatePolicy, read_private_text_policy
from app.error_codes import conversation_not_found
from app.exceptions import ConflictError, ValidationError
from app.feature_settings import MOLDY_MAIN, effective_setting
from app.models.moldy_access import AccessPreference, PrivateDraft
from app.schemas.moldy import DraftInfo, DraftPage, DraftText
from app.security.cipher import CipherError, decrypt, encrypt
from app.security.key_provider import get_active_key, get_keys
from app.services import audit_service
from app.services.ag_ui_request_digest import ag_ui_request_digest as digest
from app.services.moldy_access_state import preference, unavailable
from app.services.moldy_sessions import owner, profile_for


class Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    id: UUID
    preference_id: UUID
    command_id: UUID
    user_id: UUID
    org_id: UUID
    tenant_id: UUID
    text: str


async def _policy(db: AsyncSession, ctx: OrgContext) -> GatePolicy:
    policy = await read_private_text_policy(db, ctx.tenant_id)
    if policy.mode != "off" and not settings.conversation_gate_web_enabled:
        raise unavailable()
    return policy


async def store_locked(
    db: AsyncSession, ctx: OrgContext, pref: AccessPreference, command_id: UUID, text: str
) -> UUID:
    if (pref.user_id, pref.tenant_id, pref.org_id) != (ctx.user_id, ctx.tenant_id, ctx.org_id):
        raise conversation_not_found()
    if pref.preferred != "standard":
        raise ConflictError("ACCESS_CHANGED", "읽기 전용이라 초안을 저장할 수 없어요.")
    policy = await _policy(db, ctx)
    safe = await inspect_text(policy, text)
    if not safe.strip() or len(safe) > 12000 or "\x00" in safe:
        raise ValidationError("ACCESS_INVALID", "저장할 내용을 확인해 주세요.")
    content_digest = digest([str(pref.id), str(command_id), safe])
    receipt = await db.scalar(
        select(PrivateDraft).where(
            private_scope_predicate(PrivateDraft, ctx),
            PrivateDraft.preference_id == pref.id,
            PrivateDraft.command_id == command_id,
        )
    )
    if receipt:
        if receipt.content_digest != content_digest:
            raise ConflictError("MOLDY_REQUEST_CONFLICT", "이미 저장한 초안의 내용과 달라요.")
        return receipt.id
    data = Envelope(
        id=uuid4(), **owner(ctx), preference_id=pref.id, command_id=command_id, text=safe
    )
    try:
        sealed = encrypt(data.model_dump_json(), get_active_key())
    except (CipherError, ValueError, RuntimeError) as exc:
        raise unavailable() from exc
    db.add(
        PrivateDraft(
            id=data.id,
            **owner(ctx),
            preference_id=pref.id,
            command_id=command_id,
            encrypted=sealed,
            content_digest=content_digest,
            policy_version=policy.version,
        )
    )
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=ctx.user_id,
        owner_user_id=ctx.user_id,
        tenant_id=ctx.tenant_id,
        org_id=ctx.org_id,
        action="moldy.draft_saved",
        target_type="conversation",
        target_id=pref.main_conversation_id,
        outcome="success",
        request_id_override=str(command_id),
    )
    await db.flush()
    return data.id


async def _current(
    db: AsyncSession,
    ctx: OrgContext,
    authz: AuthzService,
) -> AccessPreference:
    await require_private_actor(db, ctx)
    profile = await profile_for(db, ctx)
    if not profile or not (await effective_setting(db, MOLDY_MAIN, ctx)).value:
        raise conversation_not_found()
    await require_agent_run(ctx, profile.agent_id, authz=authz)
    pref = await preference(db, ctx, profile)
    if not pref:
        raise conversation_not_found()
    return pref


async def list_drafts(
    db: AsyncSession,
    ctx: OrgContext,
    authz: AuthzService,
    cursor: UUID | None,
) -> DraftPage:
    pref = await _current(db, ctx, authz)
    statement = select(PrivateDraft.id, PrivateDraft.created_at).where(
        private_scope_predicate(PrivateDraft, ctx),
        PrivateDraft.preference_id == pref.id,
    )
    if cursor:
        prior = (await db.execute(statement.where(PrivateDraft.id == cursor))).one_or_none()
        if not prior:
            raise conversation_not_found()
        statement = statement.where(
            tuple_(PrivateDraft.created_at, PrivateDraft.id) < tuple_(prior.created_at, prior.id)
        )
    rows = (
        await db.execute(
            statement.order_by(PrivateDraft.created_at.desc(), PrivateDraft.id.desc()).limit(21)
        )
    ).all()
    return DraftPage(
        items=[DraftInfo(id=row.id, created_at=row.created_at) for row in rows[:20]],
        next_cursor=rows[19].id if len(rows) > 20 else None,
    )


async def open_draft(
    db: AsyncSession,
    ctx: OrgContext,
    authz: AuthzService,
    draft_id: UUID,
) -> DraftText:
    pref = await _current(db, ctx, authz)
    row = await db.scalar(
        select(PrivateDraft).where(
            private_scope_predicate(PrivateDraft, ctx),
            PrivateDraft.preference_id == pref.id,
            PrivateDraft.id == draft_id,
        )
    )
    if not row:
        raise conversation_not_found()
    policy = await _policy(db, ctx)
    try:
        data = Envelope.model_validate_json(decrypt(row.encrypted, get_keys()))
    except (CipherError, ValueError, RuntimeError):
        raise unavailable() from None
    if data != Envelope(
        id=row.id, **owner(ctx), preference_id=pref.id, command_id=row.command_id, text=data.text
    ):
        raise conversation_not_found()
    return DraftText(
        id=row.id, created_at=row.created_at, text=await inspect_text(policy, data.text)
    )
