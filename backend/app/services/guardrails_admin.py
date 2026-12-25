"""Company guardrail policy, templates and agent bindings (plan §3.4).

Company writes need ``can_manage_tenant``; the policy shares the tenant's ``updated_at``
optimistic lock with the other company policies. Agent bindings need ``agent#can_edit``.
Every change is audited with before/after values (plan §3.5, F2).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.agent_owner_settings import owner_only
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.dependencies import CurrentUser
from app.exceptions import ConflictError, NotFoundError, ValidationError
from app.guardrails import policy as guardrail_policy
from app.guardrails.rules import BUILTIN_TEMPLATES, RuleSet
from app.guardrails.templates import (
    BUILTIN_PREFIX,
    InvalidRulesError,
    company_ref,
    rule_to_json,
    rules_from_json,
)
from app.guardrails.tool_risk import DEFAULT_ACTIONS, actions_from_json
from app.models.agent import Agent
from app.models.guardrail_template import (
    AgentGuardrailBinding,
    GuardrailTemplate,
    GuardrailTemplateVersion,
)
from app.models.organization import Tenant
from app.schemas.guardrails import (
    AgentGuardrailOut,
    AgentGuardrailUpdate,
    GuardrailPolicyOut,
    GuardrailPolicyUpdate,
    GuardrailRuleOut,
    GuardrailRuleOverride,
    GuardrailTemplateChoice,
    GuardrailTemplateCreate,
    GuardrailTemplateOut,
    GuardrailTemplateRevert,
    GuardrailTemplateUpdate,
    GuardrailTemplateVersionOut,
)
from app.services import audit_service
from app.services.tenants.versioning import bump_timestamp, require_current_version
from app.tenancy.admin_context import (
    TenantAdminContext,
    TenantAdminTarget,
    load_tenant_admin_context,
)

POLICY_UPDATE = "guardrail.policy_update"
TEMPLATE_CREATE = "guardrail.template_create"
TEMPLATE_UPDATE = "guardrail.template_update"
TEMPLATE_PUBLISH = "guardrail.template_publish"
TEMPLATE_ARCHIVE = "guardrail.template_archive"
TEMPLATE_REVERT = "guardrail.template_revert"
BINDING_UPDATE = "guardrail.binding_update"


@dataclass(frozen=True, slots=True)
class CompanyMutation:
    db: AsyncSession
    request: Request
    actor: CurrentUser
    expected_version: str | None = None


def _rules_out(rules: RuleSet) -> list[GuardrailRuleOut]:
    return [GuardrailRuleOut(**rule_to_json(rule)) for rule in rules.rules]


def _choice(rules: RuleSet, name: str) -> GuardrailTemplateChoice:
    kind = "builtin" if rules.template.startswith(BUILTIN_PREFIX) else "company"
    return GuardrailTemplateChoice(
        ref=rules.template,
        name=name,
        kind=kind,
        version=rules.version,
        rules=_rules_out(rules),
        replace_warning_history=rules.replace_warning_history,
    )


async def template_choices(db: AsyncSession, tenant_id: uuid.UUID) -> list[GuardrailTemplateChoice]:
    """Built-in templates, then the company's published ones."""
    choices = [
        _choice(
            RuleSet(f"{BUILTIN_PREFIX}{name}", rules.version, rules.rules),
            name,
        )
        for name, rules in BUILTIN_TEMPLATES.items()
    ]
    templates = await db.scalars(
        select(GuardrailTemplate)
        .where(GuardrailTemplate.tenant_id == tenant_id, GuardrailTemplate.status == "published")
        .order_by(GuardrailTemplate.name)
    )
    for template in templates:
        rules = await guardrail_policy.template_rules(db, tenant_id, company_ref(template.id))
        if rules is not None:
            choices.append(_choice(rules, template.name))
    return choices


async def _audit(
    db: AsyncSession,
    request: Request | None,
    actor: CurrentUser,
    tenant_id: uuid.UUID,
    action: str,
    target: tuple[str, Any, str | None],
    before: Any,
    after: Any,
) -> None:
    target_type, target_id, target_name = target
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=actor.id,
        actor_email_snapshot=actor.email,
        owner_user_id=actor.id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        target_name_snapshot=target_name,
        outcome="success",
        request=request,
        tenant_id=tenant_id,
        metadata={"before": before, "after": after},
    )


def _policy_snapshot(tenant: Tenant) -> dict[str, Any] | None:
    saved = guardrail_policy.policy_from_settings(tenant.settings)
    return guardrail_policy.policy_to_settings(saved) if saved else None


async def policy_view(db: AsyncSession, tenant: Tenant) -> GuardrailPolicyOut:
    saved = guardrail_policy.policy_from_settings(tenant.settings)
    effective = saved or guardrail_policy.installation_policy()
    return GuardrailPolicyOut(
        mode=effective.mode,  # type: ignore[arg-type]
        default_template=effective.default_template,
        locked_rules=sorted(effective.locked_rules),
        tool_risk=dict(effective.tool_risk),  # type: ignore[arg-type]
        always_ask_tools=sorted(effective.always_ask_tools),
        saved=saved is not None,
        templates=await template_choices(db, tenant.id),
        updated_at=tenant.updated_at,
    )


async def update_policy(
    mutation: CompanyMutation, context: TenantAdminContext, payload: GuardrailPolicyUpdate
) -> GuardrailPolicyOut:
    db = mutation.db
    fresh = await load_tenant_admin_context(
        db, context.actor, TenantAdminTarget(context.tenant.id, permission="can_manage_tenant")
    )
    tenant = fresh.tenant
    require_current_version(tenant.updated_at, mutation.expected_version)
    default = None
    if payload.default_template is not None:
        default = await guardrail_policy.template_rules(db, tenant.id, payload.default_template)
        if default is None:
            raise ValidationError("GUARDRAIL_TEMPLATE_UNUSABLE", payload.default_template)
    if payload.mode in ("default", "enforced") and default is None:
        raise ValidationError("GUARDRAIL_DEFAULT_TEMPLATE_REQUIRED", payload.mode)
    known = {rule.id for rule in default.rules} if default else set()
    if unknown := sorted(set(payload.locked_rules) - known):
        raise ValidationError("GUARDRAIL_LOCKED_RULE_UNKNOWN", ", ".join(unknown))
    before = _policy_snapshot(tenant)
    previous = guardrail_policy.policy_from_settings(tenant.settings)
    tool_risk = (
        actions_from_json(payload.tool_risk)
        if payload.tool_risk is not None
        else dict(previous.tool_risk if previous else DEFAULT_ACTIONS)
    )
    always_ask = (
        frozenset(payload.always_ask_tools)
        if payload.always_ask_tools is not None
        else (previous.always_ask_tools if previous else frozenset())
    )
    policy = guardrail_policy.CompanyPolicy(
        payload.mode,
        payload.default_template,
        frozenset(payload.locked_rules),
        tool_risk,
        always_ask,
    )
    tenant.settings = {
        **(tenant.settings or {}),
        guardrail_policy.SETTINGS_KEY: guardrail_policy.policy_to_settings(policy),
    }
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await _audit(
        db,
        mutation.request,
        mutation.actor,
        tenant.id,
        POLICY_UPDATE,
        ("tenant", tenant.id, tenant.name),
        before,
        _policy_snapshot(tenant),
    )
    result = await policy_view(db, tenant)
    await db.commit()
    return result


def _template_out(template: GuardrailTemplate) -> GuardrailTemplateOut:
    return GuardrailTemplateOut(
        id=template.id,
        ref=company_ref(template.id),
        name=template.name,
        description=template.description,
        status=template.status,  # type: ignore[arg-type]
        draft_rules=template.draft_rules,
        replace_warning_history=template.replace_warning_history,
        published_version=template.published_version,
        updated_at=template.updated_at,
    )


def _validated(rules: Any) -> list[dict[str, Any]]:
    try:
        return [rule_to_json(rule) for rule in rules_from_json(rules)]
    except InvalidRulesError as exc:
        raise ValidationError("GUARDRAIL_RULES_INVALID", str(exc)) from exc


async def _template(
    db: AsyncSession, tenant_id: uuid.UUID, template_id: uuid.UUID
) -> GuardrailTemplate:
    template = await db.get(GuardrailTemplate, template_id)
    if template is None or template.tenant_id != tenant_id:
        raise NotFoundError("GUARDRAIL_TEMPLATE_NOT_FOUND", "가드레일 템플릿을 찾을 수 없습니다")
    return template


def _claim_version(template: GuardrailTemplate, mutation: CompanyMutation) -> None:
    """Reject a stale ``If-Match`` and move the template's version past it."""
    require_current_version(template.updated_at, mutation.expected_version)
    template.updated_at = bump_timestamp(template.updated_at)


async def _company_admin(mutation: CompanyMutation, context: TenantAdminContext) -> Tenant:
    fresh = await load_tenant_admin_context(
        mutation.db,
        context.actor,
        TenantAdminTarget(context.tenant.id, permission="can_manage_tenant"),
    )
    return fresh.tenant


async def list_templates(db: AsyncSession, tenant_id: uuid.UUID) -> list[GuardrailTemplateOut]:
    rows = await db.scalars(
        select(GuardrailTemplate)
        .where(GuardrailTemplate.tenant_id == tenant_id)
        .order_by(GuardrailTemplate.name, GuardrailTemplate.id)
    )
    return [_template_out(row) for row in rows]


async def create_template(
    mutation: CompanyMutation, context: TenantAdminContext, payload: GuardrailTemplateCreate
) -> GuardrailTemplateOut:
    db = mutation.db
    tenant = await _company_admin(mutation, context)
    replace_warnings = False
    if payload.copy_from is not None:
        source = await guardrail_policy.template_rules(db, tenant.id, payload.copy_from)
        if source is None:
            raise ValidationError("GUARDRAIL_TEMPLATE_UNUSABLE", payload.copy_from)
        rules = [rule_to_json(rule) for rule in source.rules]
        replace_warnings = source.replace_warning_history
    else:
        rules = _validated(payload.rules)
    template = GuardrailTemplate(
        tenant_id=tenant.id,
        name=payload.name,
        description=payload.description,
        status="draft",
        draft_rules=rules,
        replace_warning_history=replace_warnings
        if payload.replace_warning_history is None
        else payload.replace_warning_history,
        created_by=mutation.actor.id,
    )
    db.add(template)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError("GUARDRAIL_TEMPLATE_NAME_TAKEN", payload.name) from exc
    await _audit(
        db,
        mutation.request,
        mutation.actor,
        tenant.id,
        TEMPLATE_CREATE,
        ("guardrail_template", template.id, template.name),
        None,
        {
            "name": template.name,
            "copy_from": payload.copy_from,
            "rules": len(rules),
            "replace_warning_history": template.replace_warning_history,
        },
    )
    await db.commit()
    await db.refresh(template)
    return _template_out(template)


async def update_template(
    mutation: CompanyMutation,
    context: TenantAdminContext,
    template_id: uuid.UUID,
    payload: GuardrailTemplateUpdate,
) -> GuardrailTemplateOut:
    db = mutation.db
    tenant = await _company_admin(mutation, context)
    template = await _template(db, tenant.id, template_id)
    if template.status == "archived":
        raise ConflictError("GUARDRAIL_TEMPLATE_ARCHIVED", template.name)
    _claim_version(template, mutation)
    before = {
        "name": template.name,
        "description": template.description,
        "rules": template.draft_rules,
        "replace_warning_history": template.replace_warning_history,
    }
    if payload.name is not None:
        template.name = payload.name
    if payload.description is not None:
        template.description = payload.description
    if payload.replace_warning_history is not None:
        template.replace_warning_history = payload.replace_warning_history
    if payload.rules is not None:
        template.draft_rules = _validated(payload.rules)
    after = {
        "name": template.name,
        "description": template.description,
        "rules": template.draft_rules,
        "replace_warning_history": template.replace_warning_history,
    }
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError("GUARDRAIL_TEMPLATE_NAME_TAKEN", payload.name or "") from exc
    await _audit(
        db,
        mutation.request,
        mutation.actor,
        tenant.id,
        TEMPLATE_UPDATE,
        ("guardrail_template", template.id, template.name),
        before,
        after,
    )
    await db.commit()
    await db.refresh(template)
    return _template_out(template)


def _publish(
    mutation: CompanyMutation,
    tenant_id: uuid.UUID,
    template: GuardrailTemplate,
    rules: list[dict[str, Any]],
) -> int:
    """Freeze ``rules`` as the template's next version and make it the published one."""
    version = (template.published_version or 0) + 1
    mutation.db.add(
        GuardrailTemplateVersion(
            tenant_id=tenant_id,
            template_id=template.id,
            version=version,
            rules=rules,
            replace_warning_history=template.replace_warning_history,
            published_by=mutation.actor.id,
        )
    )
    template.published_version = version
    template.status = "published"
    return version


async def publish_template(
    mutation: CompanyMutation, context: TenantAdminContext, template_id: uuid.UUID
) -> GuardrailTemplateOut:
    """Freeze the draft as the next version; runs already started keep their pinned rules."""
    db = mutation.db
    tenant = await _company_admin(mutation, context)
    template = await _template(db, tenant.id, template_id)
    if template.status == "archived":
        raise ConflictError("GUARDRAIL_TEMPLATE_ARCHIVED", template.name)
    _claim_version(template, mutation)
    rules = _validated(template.draft_rules)
    before = template.published_version
    version = _publish(mutation, tenant.id, template, rules)
    await _audit(
        db,
        mutation.request,
        mutation.actor,
        tenant.id,
        TEMPLATE_PUBLISH,
        ("guardrail_template", template.id, template.name),
        {"version": before},
        {
            "version": version,
            "rules": rules,
            "replace_warning_history": template.replace_warning_history,
        },
    )
    await db.commit()
    await db.refresh(template)
    return _template_out(template)


async def archive_template(
    mutation: CompanyMutation, context: TenantAdminContext, template_id: uuid.UUID
) -> GuardrailTemplateOut:
    db = mutation.db
    tenant = await _company_admin(mutation, context)
    template = await _template(db, tenant.id, template_id)
    _claim_version(template, mutation)
    policy = guardrail_policy.policy_from_settings(tenant.settings)
    if policy is not None and policy.default_template == company_ref(template.id):
        raise ConflictError("GUARDRAIL_TEMPLATE_IN_USE", template.name)
    before = template.status
    template.status = "archived"
    await _audit(
        db,
        mutation.request,
        mutation.actor,
        tenant.id,
        TEMPLATE_ARCHIVE,
        ("guardrail_template", template.id, template.name),
        {"status": before},
        {"status": "archived"},
    )
    await db.commit()
    await db.refresh(template)
    return _template_out(template)


async def list_versions(
    db: AsyncSession, tenant_id: uuid.UUID, template_id: uuid.UUID
) -> list[GuardrailTemplateVersionOut]:
    """Published versions, newest first."""
    template = await _template(db, tenant_id, template_id)
    rows = await db.scalars(
        select(GuardrailTemplateVersion)
        .where(GuardrailTemplateVersion.template_id == template.id)
        .order_by(GuardrailTemplateVersion.version.desc())
    )
    return [
        GuardrailTemplateVersionOut(
            version=row.version,
            rules=[GuardrailRuleOut(**rule) for rule in row.rules],
            replace_warning_history=row.replace_warning_history,
            published_at=row.created_at,
            published_by=row.published_by,
        )
        for row in rows
    ]


async def revert_template(
    mutation: CompanyMutation,
    context: TenantAdminContext,
    template_id: uuid.UUID,
    payload: GuardrailTemplateRevert,
) -> GuardrailTemplateOut:
    """Publish an earlier version's rules as the next version; history stays as it was.

    The draft becomes those rules too, so the next edit starts from what is published.
    Runs already started keep their pinned rules, like any publish.
    """
    db = mutation.db
    tenant = await _company_admin(mutation, context)
    template = await _template(db, tenant.id, template_id)
    _claim_version(template, mutation)
    if template.status == "archived":
        raise ConflictError("GUARDRAIL_TEMPLATE_ARCHIVED", template.name)
    source = await db.scalar(
        select(GuardrailTemplateVersion).where(
            GuardrailTemplateVersion.template_id == template.id,
            GuardrailTemplateVersion.version == payload.version,
        )
    )
    if source is None:
        raise NotFoundError("GUARDRAIL_TEMPLATE_VERSION_NOT_FOUND", str(payload.version))
    if payload.version == template.published_version:
        raise ConflictError("GUARDRAIL_TEMPLATE_VERSION_CURRENT", str(payload.version))
    before = template.published_version
    template.draft_rules = list(source.rules)
    template.replace_warning_history = source.replace_warning_history
    version = _publish(mutation, tenant.id, template, list(source.rules))
    await _audit(
        db,
        mutation.request,
        mutation.actor,
        tenant.id,
        TEMPLATE_REVERT,
        ("guardrail_template", template.id, template.name),
        {"version": before},
        {"version": version, "from_version": payload.version},
    )
    await db.commit()
    await db.refresh(template)
    return _template_out(template)


async def _agent(db: AsyncSession, agent_id: uuid.UUID, scope: OrgContext) -> Agent:
    agent = await db.scalar(
        select(Agent).where(Agent.id == agent_id, private_scope_predicate(Agent, scope))
    )
    if agent is None:
        raise NotFoundError("AGENT_NOT_FOUND", "에이전트를 찾을 수 없습니다")
    return agent


def _binding_snapshot(binding: AgentGuardrailBinding | None) -> dict[str, Any]:
    if binding is None:
        return {"mode": "inherit", "template_ref": None, "rule_overrides": {}}
    return {
        "mode": binding.mode,
        "template_ref": binding.template_ref,
        "rule_overrides": binding.rule_overrides or {},
    }


async def binding_view(
    db: AsyncSession, agent_id: uuid.UUID, scope: OrgContext
) -> AgentGuardrailOut:
    agent = await _agent(db, agent_id, scope)
    return await _binding_out(db, agent)


async def _binding_out(db: AsyncSession, agent: Agent) -> AgentGuardrailOut:
    tenant = await db.get(Tenant, agent.tenant_id)
    policy = (
        guardrail_policy.policy_from_settings(tenant.settings if tenant else None)
        or guardrail_policy.installation_policy()
    )
    binding = _binding_snapshot(await db.get(AgentGuardrailBinding, agent.id))
    effective = await guardrail_policy.resolve(db, agent.tenant_id, agent.id, agent.runtime_profile)
    choices = await template_choices(db, agent.tenant_id)
    effective_name = next(
        (item.name for item in choices if effective and item.ref == effective.template),
        effective.template if effective else "",
    )
    return AgentGuardrailOut(
        mode=binding["mode"],
        template_ref=binding["template_ref"],
        rule_overrides={
            key: GuardrailRuleOverride(**value)
            for key, value in binding["rule_overrides"].items()
            if isinstance(value, dict)
        },
        policy_mode=policy.mode,  # type: ignore[arg-type]
        policy_default_template=policy.default_template,
        locked_rules=sorted(policy.locked_rules),
        tool_risk=dict(policy.tool_risk),  # type: ignore[arg-type]
        effective=_choice(effective, effective_name) if effective else None,
        templates=choices,
    )


async def update_binding(
    db: AsyncSession,
    agent_id: uuid.UUID,
    scope: OrgContext,
    payload: AgentGuardrailUpdate,
    *,
    actor: CurrentUser,
    request: Request | None,
) -> AgentGuardrailOut:
    agent = await _agent(db, agent_id, scope)
    tenant = await db.get(Tenant, agent.tenant_id)
    policy = (
        guardrail_policy.policy_from_settings(tenant.settings if tenant else None)
        or guardrail_policy.installation_policy()
    )
    if policy.mode == "enforced" and payload.mode != "inherit":
        raise ConflictError("GUARDRAIL_POLICY_ENFORCED", "회사 정책이 템플릿을 고정합니다")
    if payload.mode == "template":
        usable = payload.template_ref and await guardrail_policy.template_rules(
            db, agent.tenant_id, payload.template_ref
        )
        if not usable:
            raise ValidationError("GUARDRAIL_TEMPLATE_UNUSABLE", payload.template_ref or "")
    if locked := sorted(set(payload.rule_overrides) & policy.locked_rules):
        raise ConflictError("GUARDRAIL_RULE_LOCKED", ", ".join(locked))
    binding = await db.get(AgentGuardrailBinding, agent.id)
    before = _binding_snapshot(binding)
    wanted = {
        "mode": payload.mode,
        "template_ref": payload.template_ref if payload.mode == "template" else None,
        "rule_overrides": {key: rule.model_dump() for key, rule in payload.rule_overrides.items()},
    }
    if actor.id != agent.user_id and wanted != before:
        raise owner_only(["guardrails"])
    if binding is None:
        binding = AgentGuardrailBinding(agent_id=agent.id, tenant_id=agent.tenant_id)
        db.add(binding)
    binding.mode = payload.mode
    binding.template_ref = payload.template_ref if payload.mode == "template" else None
    binding.rule_overrides = {
        key: value.model_dump() for key, value in payload.rule_overrides.items()
    }
    binding.updated_by = actor.id
    await db.flush()
    await _audit(
        db,
        request,
        actor,
        agent.tenant_id,
        BINDING_UPDATE,
        ("agent", agent.id, agent.name),
        before,
        _binding_snapshot(binding),
    )
    result = await _binding_out(db, agent)
    await db.commit()
    return result
