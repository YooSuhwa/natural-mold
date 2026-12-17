"""Bind a reviewed image endpoint to its owner's current encrypted credential."""

import asyncio
import re
from uuid import UUID

from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import select

from app.agent_runtime import execution_plans as p
from app.agent_runtime.skill_adapters import apimaster as api
from app.authz.execution_access import utc
from app.authz.org_context import active_memberships
from app.config import settings
from app.exceptions import AppError
from app.marketplace import credential_requirements as keys
from app.marketplace import skill_execution_profiles as profiles
from app.models.credential import Credential
from app.models.marketplace import SkillCredentialBinding
from app.models.organization import Organization, Tenant
from app.models.skill import AgentSkillLink, Skill
from app.models.skill_execution import ImageItem, SkillPlan
from app.models.user import User
from app.outbound.destination import CredentialDestination, OutboundBlockedError, check_destination
from app.seed.default_marketplace_skills import IMAGE_SKILL_REQUIREMENTS
from app.services import image_model_connection
from app.services.execution_contract.identity import digest

REQUIREMENT = keys.CredentialRequirement.from_json(IMAGE_SKILL_REQUIREMENTS[0])


async def _attached(db, fence, agent_id):
    owner = fence.tenant
    pairs = (
        await db.execute(
            select(Skill.id, AgentSkillLink.config)
            .join(AgentSkillLink, AgentSkillLink.skill_id == Skill.id)
            .where(
                AgentSkillLink.agent_id == agent_id,
                AgentSkillLink.link_status == "active",
                Skill.tenant_id == owner.tenant_id,
                Skill.org_id == owner.org_id,
                Skill.user_id == owner.user_id,
                Skill.slug == "image-generation",
            )
            .with_for_update(of=AgentSkillLink)
        )
    ).all()
    p.require(len(pairs) == 1, "connection_required")
    skill_id, config = pairs[0]
    skill, proof = await profiles.inspect_link(db, fence, agent_id, skill_id)
    profile = await profiles.registered(db, skill, proof)
    spec = profile.spec if profile else {}
    p.require(
        spec.get("adapter") == "image"
        and spec.get("adapter_version") == 1
        and spec.get("image_digest"),
        "profile_changed",
    )
    await db.execute(
        select(SkillCredentialBinding.id)
        .filter_by(skill_id=skill_id, user_id=owner.user_id, requirement_key=REQUIREMENT.key)
        .with_for_update()
    )
    choices = await keys.run_keys(db, skill=skill, context=owner, agent_skill_config=config)
    p.require(len(choices) == 1, "connection_required")
    req, _, cred = choices[0]
    p.require(
        req.key == REQUIREMENT.key
        and req.required
        and req.definition_key == REQUIREMENT.definition_key
        and cred
        and len(proof.connection_revisions) == 1
        and proof.connection_revisions[0][0] == cred.id,
        "connection_required",
    )
    return owner.user_id, proof.connection_revisions[0], spec["image_digest"]


async def _original(db, scope, link):
    item = await db.get_one(ImageItem, link.item_id)
    plan = await db.get_one(SkillPlan, item.plan_id)
    p.require(
        (scope.tenant_id, scope.org_id)
        == (plan.tenant_id, plan.org_id)
        == (item.tenant_id, item.org_id)
        and item.user_id == plan.user_id
        and plan.plan_digest == digest(plan.plan)
        and plan.plan["quote"]["item_id"] == str(item.item_id)
        and plan.plan["quote"]["provider"] == plan.plan["target"]["price"][0]
    )
    target = plan.plan["target"]
    price = target["price"]
    p.require(
        item.fingerprint == digest(price)
        and target["connection"] == [price[2:4]]
        and target["runner"] == ["image", 1, price[4]]
        and price[0] in ("apimaster", "openai", "openai_compatible", "openrouter")
    )
    return plan.user_id, (UUID(price[2]), price[3]), price[4], price[6]


async def resolve(db, fence, agent_id, recovery):
    try:
        contracts = await asyncio.to_thread(
            api.legacy_contracts, settings.skill_apimaster_contracts_file
        )
        if not contracts and not settings.image_model_contracts_file:
            return None
        if recovery:
            link, attempt = recovery
            owner, binding, engine, rate = await _original(db, fence, link)
            scope = fence
        else:
            owner, binding, engine = await _attached(db, fence, agent_id)
            scope = fence.tenant
        matches = [c for c in contracts if (c.credential_id, c.revision) == binding]
        if recovery:
            membership = active_memberships(owner).where(
                Organization.id == scope.org_id,
                Tenant.id == scope.tenant_id,
                Organization.status == "active",
                Tenant.status == "active",
            )
            if not await db.scalar(membership) or not await db.scalar(
                select(User.id).filter_by(id=owner, is_active=True)
            ):
                return None
        else:
            matches = [c for c in matches if not c.lookup_only]
        if not matches and not settings.image_model_contracts_file:
            return None
        cred = await db.scalar(
            select(Credential)
            .filter_by(
                id=binding[0],
                user_id=owner,
                tenant_id=scope.tenant_id,
                org_id=scope.org_id,
                scope="personal",
                status="active",
                is_system=False,
                definition_key=REQUIREMENT.definition_key,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if not cred or cred.connection_revision != binding[1]:
            return None
        opened, _ = await keys.open_skill_credentials([(REQUIREMENT, cred)])
        if REQUIREMENT.key not in opened:
            return None
        fields = opened[REQUIREMENT.key].decrypted
        key = fields.get("api_key", "")
        base = fields.get("base_url", "").removesuffix("/")
        model = fields.get("image_model", "").strip()
        if not re.fullmatch(r"[!-~]{1,4096}", key):
            return None
        check_destination(
            base, CredentialDestination(tuple(cred.allowed_hosts or ()), empty_ok=True)
        )
        if base != api.BASE or (model or api.MODEL) != api.MODEL or not matches:
            if matches and not recovery:
                return None
            model = model or (
                "openai/gpt-5.4-image-2"
                if base == "https://openrouter.ai/api/v1"
                else "gpt-image-2"
            )
            return await image_model_connection.connect(
                db,
                scope,
                binding,
                engine,
                base,
                model,
                SecretStr(key),
                recovery=(utc(attempt.started_at).date(), rate, link.provider)
                if recovery
                else None,
            )
        if recovery:
            for contract in matches:
                service = api.APIMaster(
                    contract, engine, SecretStr(key), utc(attempt.started_at).date()
                )
                if service.matches_rate(rate) and link.provider == digest(
                    [service.name, service.account]
                ):
                    return service
            return None
        if len(matches) == 1:
            return api.APIMaster(matches[0], engine, SecretStr(key))
    except (
        AppError,
        HTTPException,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        RecursionError,
        OutboundBlockedError,
    ):
        return None
    return None
