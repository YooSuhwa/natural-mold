from datetime import UTC, datetime, timedelta
from secrets import compare_digest, token_urlsafe
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.moldy_private import live_epoch, owned_tab
from app.authz.org_context import OrgContext
from app.authz.service import AuthzService
from app.config import settings
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.policy import GatePolicy, read_private_text_policy
from app.error_codes import conversation_not_found, model_not_found
from app.exceptions import ConflictError
from app.feature_settings import MOLDY_MAIN, effective_setting
from app.models.moldy import MoldyPrivateSession
from app.schemas.moldy_private import OpenTab, Snapshot
from app.security.key_provider import get_active_key
from app.security.moldy_private_text import TemporaryText, load_session_text, save_session_text
from app.services.ag_ui_request_digest import ag_ui_request_digest as digest
from app.services.moldy_sessions import _models, owner


def inactive() -> ConflictError:
    return ConflictError(
        "MOLDY_PRIVATE_UNAVAILABLE",
        "시크릿 대화를 계속할 수 없어요. 연결과 조직 설정을 확인해 주세요.",
    )


def text_for(row: MoldyPrivateSession) -> TemporaryText:
    try:
        return load_session_text(row)
    except ValueError:
        raise inactive() from None


def seal(row: MoldyPrivateSession, data: TemporaryText) -> None:
    try:
        save_session_text(row, data)
    except ValueError:
        raise inactive() from None


async def policy_for(db: AsyncSession, ctx: OrgContext) -> GatePolicy:
    if (await effective_setting(db, MOLDY_MAIN, ctx)).value is not True:
        raise conversation_not_found()
    try:
        policy = await read_private_text_policy(db, ctx.tenant_id)
    except GateRejected:
        raise inactive() from None
    if policy.mode != "off" and not settings.conversation_gate_web_enabled:
        raise inactive()
    return policy


def snapshot(row: MoldyPrivateSession) -> Snapshot:
    return Snapshot(
        session_id=row.id,
        expires_at=row.expires_at.replace(tzinfo=UTC),
        messages=text_for(row).messages,
        revision=row.revision,
        pending=row.pending is not None,
    )


async def assign(db: AsyncSession, row: MoldyPrivateSession) -> OpenTab:
    lease = token_urlsafe(32)
    row.lease_digest = digest(lease)
    row.resume_digest = ""
    db.add(row)
    await db.flush()
    response = OpenTab(**snapshot(row).model_dump(), lease=lease)
    await db.commit()
    return response


async def start(
    db: AsyncSession, ctx: OrgContext, login: UUID | None, model: UUID, authz: AuthzService
) -> OpenTab:
    epoch = await live_epoch(db, ctx, login)
    policy = await policy_for(db, ctx)
    if not any(choice.id == model for choice in await _models(db, ctx, authz)):
        raise model_not_found()
    get_active_key()
    return await assign(
        db,
        MoldyPrivateSession(
            **owner(ctx),
            login_id=login,
            login_epoch=epoch,
            model_id=model,
            policy_version=policy.version,
            revision=0,
            expires_at=datetime.now(UTC) + timedelta(hours=24),
        ),
    )


async def tab(
    db: AsyncSession,
    ctx: OrgContext,
    login: UUID | None,
    uid: UUID,
    token: SecretStr,
    *,
    resume: bool = False,
    closing: bool = False,
) -> MoldyPrivateSession:
    row = await owned_tab(db, ctx, login, uid)
    expected = (
        row.resume_digest
        if resume and not row.lease_digest
        else row.lease_digest
        if not resume
        else None
    )
    if not expected or not compare_digest(expected, digest(token.get_secret_value())):
        raise conversation_not_found()
    if not closing and (await policy_for(db, ctx)).version != row.policy_version:
        raise inactive()
    return row


async def release(db: AsyncSession, row: MoldyPrivateSession, resume: SecretStr) -> None:
    ref = digest(resume.get_secret_value())
    if row.lease_digest == ref:
        raise inactive()
    row.lease_digest = None
    row.resume_digest = ref
    await db.commit()
