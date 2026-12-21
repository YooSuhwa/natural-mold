from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import overrides, tool_grants
from app.approvals.moldy_access import (
    DRAFT,
    DRAFT_DESTINATION,
    DRAFT_REF,
    DRAFT_VERSION,
    DraftDecision,
    Preference,
    draft_decision,
    observe,
)
from app.approvals.tool_modes import ToolApprovalPlan, legacy_always_from
from app.authz.login_scope import login_owned_by
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.policy import read_private_text_policy
from app.error_codes import conversation_not_found
from app.exceptions import AppError, ConflictError
from app.guardrails.approval import has_approval_rules
from app.guardrails.policy import GuardrailPolicyError, resolve, tool_risk_from_settings
from app.models.agent import Agent
from app.models.login_session import LoginSession
from app.models.moldy import MoldyProfile
from app.models.moldy_access import AccessPreference, AccessSession
from app.models.organization import Organization, Tenant
from app.schemas.moldy import AccessOption, AccessState, Address
from app.services.ag_ui_request_digest import ag_ui_request_digest as digest
from app.services.moldy_models import busy_for_change, selection


def now() -> datetime:
    return datetime.now(UTC)


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def changed(expired: bool = False) -> ConflictError:
    observe("expired" if expired else "reconfirm")
    if expired:
        return ConflictError("ACCESS_EXPIRED", "허용 시간이 끝났어요. 액세스를 다시 확인해 주세요.")
    return ConflictError("ACCESS_CHANGED", "다른 창에서 설정이 바뀌었어요. 다시 확인해 주세요.")


def unavailable() -> AppError:
    observe("unavailable")
    return AppError(
        "ACCESS_UNAVAILABLE", "설정을 확인할 수 없어요. 다시 시도해 주세요.", status=503
    )


async def preference(
    db: AsyncSession,
    ctx: OrgContext,
    profile: MoldyProfile,
    *,
    create: bool = False,
    initial: Preference = "standard",
    lock: bool = False,
) -> AccessPreference | None:
    from app.services.moldy_sessions import owner

    if profile.main_conversation_id is None:
        return None
    query = (
        select(AccessPreference)
        .where(
            private_scope_predicate(AccessPreference, ctx),
            AccessPreference.profile_id == profile.id,
            AccessPreference.main_conversation_id == profile.main_conversation_id,
            AccessPreference.main_generation == profile.main_generation,
        )
        .execution_options(populate_existing=True)
    )
    row = await db.scalar(query.with_for_update() if lock else query)
    if row is None and create:
        row = AccessPreference(
            **owner(ctx),
            profile_id=profile.id,
            main_conversation_id=profile.main_conversation_id,
            main_generation=profile.main_generation,
            preferred=initial,
            defer_bundle=initial == "read_only",
        )
        db.add(row)
        await db.flush()
    return row


@dataclass(frozen=True, slots=True)
class Policy:
    decision: DraftDecision
    digest: str
    scope: str
    available: bool
    valid: bool = True


async def policy_for(
    db: AsyncSession,
    ctx: OrgContext,
    profile: MoldyProfile,
    address: Address,
) -> Policy:
    agent = await db.scalar(
        select(Agent)
        .where(
            private_scope_predicate(Agent, ctx),
            Agent.id == profile.agent_id,
            Agent.is_moldy_managed.is_(True),
            Agent.archived_at.is_(None),
            Agent.status == "active",
            Agent.runtime_profile == "standard",
            Agent.identity_mode == "fixed",
        )
        .execution_options(populate_existing=True)
    )
    if not agent or not address.execution_conversation_id:
        raise conversation_not_found()
    company_row = (
        await db.execute(
            select(Tenant.settings, Tenant.updated_at, Organization.updated_at)
            .join(Organization, Organization.tenant_id == Tenant.id)
            .where(Tenant.id == ctx.tenant_id, Organization.id == ctx.org_id)
        )
    ).one_or_none()
    if not company_row:
        raise conversation_not_found()
    company_settings, tenant_at, org_at = company_row
    try:
        company = await tool_risk_from_settings(
            db, ctx.tenant_id, company_settings, resource_key=DRAFT_REF.key
        )
        rules = await resolve(db, ctx.tenant_id, agent.id, agent.runtime_profile)
        override = await overrides.read(db, ctx, agent.id)
        approval = overrides.overlay(tool_grants.settings_of(agent), override)
    except (GuardrailPolicyError, ValueError):
        return Policy(
            draft_decision(ToolApprovalPlan("chat")),
            digest(["policy_unavailable", str(profile.id)]),
            digest([str(profile.id), address.main_generation, address.context_revision]),
            available=False,
            valid=False,
        )
    grants = await tool_grants.live(db, address.execution_conversation_id)
    plan = ToolApprovalPlan(
        "chat",
        settings=approval,
        company=company,
        grants=grants,
        legacy_always=legacy_always_from(agent.middleware_configs),
    )
    decision = draft_decision(plan)
    if has_approval_rules(rules):
        decision = DraftDecision(decision.existing, False)
    action_policy = company.tool_policy(DRAFT_REF) if company else None
    active = settings.moldy_full_access_enabled and settings.moldy_access_ui_enabled
    try:
        protection = await read_private_text_policy(db, ctx.tenant_id)
        protection_version = protection.version
    except GateRejected:
        protection_version = None
        active = False
    fingerprint = digest(
        [
            utc(tenant_at).isoformat(),
            utc(org_at).isoformat(),
            protection_version,
            [rules.template, rules.version, has_approval_rules(rules)] if rules else None,
            dict(company.actions) if company else None,
            sorted(company.always_ask) if company else [],
            action_policy.to_json() if action_policy else None,
            sorted(plan.legacy_always),
            sorted(grants),
            override.revision if override else None,
            approval.model_dump(mode="json") if approval else None,
            selection(agent),
            active,
        ]
    )
    scope = digest(
        [
            DRAFT_REF.key,
            DRAFT_VERSION,
            DRAFT_DESTINATION,
            str(ctx.user_id),
            str(ctx.tenant_id),
            str(ctx.org_id),
            str(profile.id),
            str(address.main_conversation_id),
            address.main_generation,
            address.context_revision,
            str(address.execution_conversation_id),
            address.checkpoint_id,
            str(agent.model_id),
        ]
    )
    return Policy(decision, fingerprint, scope, active)


@dataclass(frozen=True, slots=True)
class Login:
    id: UUID
    epoch: int
    expires: datetime


async def live_login(
    db: AsyncSession,
    ctx: OrgContext,
    login_id: UUID | None,
    *,
    lock: bool = False,
) -> Login | None:
    if login_id is None:
        return None
    query = select(LoginSession.private_epoch, LoginSession.expires_at).where(
        LoginSession.id == login_id,
        login_owned_by(ctx.user_id),
        LoginSession.revoked_at.is_(None),
    )
    row = (await db.execute(query.with_for_update(read=True) if lock else query)).one_or_none()
    if not row or utc(row.expires_at) <= now():
        return None
    return Login(login_id, row.private_epoch, utc(row.expires_at))


@dataclass(frozen=True, slots=True)
class Snapshot:
    view: AccessState
    preference: AccessPreference | None
    login: Login | None
    policy: Policy
    grant: AccessSession | None

    def check(self, expected: str) -> None:
        if expected != self.view.revision:
            raise changed(self.view.reason == "expired")


def initial_access() -> AccessState:
    return AccessState(
        preferred="standard",
        effective="standard",
        revision=digest(["initial"]),
        options={
            "standard": AccessOption(enabled=True),
            "read_only": AccessOption(enabled=True),
            "full": AccessOption(enabled=False, reason="first"),
        },
    )


async def snapshot(
    db: AsyncSession,
    ctx: OrgContext,
    profile: MoldyProfile,
    address: Address,
    login_id: UUID | None,
    *,
    lock: bool = False,
    create: bool = False,
    check_busy: bool = False,
    model_available: bool = True,
) -> Snapshot:
    row = await preference(db, ctx, profile, create=create, lock=lock)
    preferred = cast(Preference, row.preferred if row else "standard")
    login = await live_login(db, ctx, login_id, lock=lock)
    policy = await policy_for(db, ctx, profile, address)
    grant = None
    reason = None
    if not policy.valid:
        why = "unavailable"
    elif preferred == "read_only":
        why = "standard_required"
    elif not model_available:
        why = "model"
    elif not login:
        why = "login"
    elif not policy.available:
        why = "unavailable"
    elif not policy.decision.eligible:
        why = "policy"
    else:
        why = None
    if login and row:
        grant = await db.scalar(
            select(AccessSession)
            .where(
                private_scope_predicate(AccessSession, ctx),
                AccessSession.preference_id == row.id,
                AccessSession.login_id == login.id,
                AccessSession.confirmed_at.is_not(None),
                AccessSession.revoked_at.is_(None),
            )
            .execution_options(populate_existing=True)
        )
        if grant and (
            why
            or grant.login_epoch != login.epoch
            or grant.scope_digest != policy.scope
            or grant.policy_digest != policy.digest
            or grant.action_id != DRAFT
            or grant.context_revision != address.context_revision
            or utc(grant.expires_at) <= now()
        ):
            reason = "expired" if utc(grant.expires_at) <= now() else "revoked"
            grant = None
    model_busy = check_busy and await busy_for_change(db, ctx, profile.agent_id)
    if not why and not grant and model_busy:
        why = "busy"
    revision = digest(
        [
            "access-v1",
            row.version if row else 1,
            preferred,
            policy.digest,
            policy.scope,
            str(login.id) if login else None,
            login.epoch if login else None,
            str(grant.id) if grant else None,
        ]
    )
    state = AccessState(
        preferred=preferred,
        model_busy=model_busy,
        effective="full" if grant else preferred,
        revision=revision,
        expires_at=utc(grant.expires_at) if grant else None,
        reason=reason if policy.valid else "policy_error",
        options={
            "standard": AccessOption(enabled=policy.valid),
            "read_only": AccessOption(enabled=True),
            "full": AccessOption(enabled=why is None, reason=why),
        },
        eligible_actions=[DRAFT] if not why else [],
    )
    return Snapshot(state, row, login, policy, grant)
