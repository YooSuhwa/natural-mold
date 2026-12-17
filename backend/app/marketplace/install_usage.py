"""Reserve one automatic case generation per installed skill version, before sending."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid5

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.skill_builder.agent import SkillBuilderChatModel
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.authz.skill_binding_scope import private_skill_child_predicate
from app.models.marketplace import MarketplaceInstallation
from app.models.model import Model
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationSet
from app.models.token_usage import TokenUsage
from app.services.followup_usage import system_catalog_model, system_model_usage
from app.services.spend_events import link_usage
from app.services.spend_flush import write_daily_spend
from app.services.spend_writer import SpendEntry
from app.tenancy.limits import Subject, UsageLimits


async def claim_generation(
    db: AsyncSession,
    installation: MarketplaceInstallation,
    skill: Skill,
    built: SkillBuilderChatModel,
) -> Callable[[object, Decimal | None], Awaitable[None]] | None:
    ctx = OrgContext(
        tenant_id=installation.tenant_id, org_id=installation.org_id, user_id=installation.user_id
    )
    version = installation.version_id
    if not version or not await db.scalar(
        select(MarketplaceInstallation.id)
        .join(Skill, Skill.id == MarketplaceInstallation.installed_skill_id)
        .where(
            private_scope_predicate(MarketplaceInstallation, ctx),
            MarketplaceInstallation.id == installation.id,
            MarketplaceInstallation.version_id == version,
            MarketplaceInstallation.install_status.in_(("active", "needs_setup")),
            Skill.id == skill.id,
            private_scope_predicate(Skill, ctx),
        )
        .with_for_update()
    ):
        raise ValueError("Installation changed")
    existing = await db.scalar(
        select(SkillEvaluationSet.id)
        .where(
            SkillEvaluationSet.skill_id == skill.id,
            private_skill_child_predicate(SkillEvaluationSet, ctx),
            SkillEvaluationSet.source_kind == "llm_generated",
            SkillEvaluationSet.generation_strategy["marketplace_version_id"].as_string()
            == str(version),
        )
        .limit(1)
    )
    if existing:
        return None
    await UsageLimits.check(db, Subject(ctx.tenant_id, ctx.org_id, ctx.user_id))
    model = await system_catalog_model(db, ctx, built.catalog) if built.catalog else None
    event = uuid5(installation.id, f"skill-evaluation/{skill.id}/{version}")
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    won = await db.scalar(
        insert(TokenUsage)
        .values(
            id=event,
            tenant_id=ctx.tenant_id,
            org_id=ctx.org_id,
            caller_user_id=ctx.user_id,
            resource_owner_user_id=ctx.user_id,
            run_source="INSTALL_PENDING",
            invoker_type="user",
            model_name=built.model_name[:100],
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            llm_credential_scope="tenant"
            if built.catalog and built.catalog.tenant_credential
            else None,
        )
        .on_conflict_do_nothing(index_elements=["id"])
        .returning(TokenUsage.id)
    )
    if not won:
        return None

    async def settle(response: object, gateway_cost: Decimal | None) -> None:
        row = await db.scalar(
            select(TokenUsage)
            .where(
                TokenUsage.id == event,
                TokenUsage.tenant_id == ctx.tenant_id,
                TokenUsage.org_id == ctx.org_id,
                TokenUsage.caller_user_id == ctx.user_id,
                TokenUsage.run_source == "INSTALL_PENDING",
            )
            .with_for_update()
        )
        if not row:
            return
        usage = system_model_usage(response, model)
        price = usage["estimated_cost"] if usage else None
        cost = Decimal(str(price)) if price else gateway_cost
        row.run_source = "SKILL_INSTALL" if usage else "INSTALL_UNMEASURED"
        if usage or cost is not None:
            row.prompt_tokens = usage["prompt_tokens"] if usage else 0
            row.completion_tokens = usage["completion_tokens"] if usage else 0
            row.total_tokens = row.prompt_tokens + row.completion_tokens
            row.estimated_cost = cost
            model_id = (
                await db.scalar(
                    select(Model.id)
                    .where(Model.id == model.id)
                    .with_for_update(read=True, key_share=True)
                )
                if model
                else None
            )
            await write_daily_spend(
                db,
                [
                    SpendEntry(
                        event_id=event,
                        date=datetime.now(UTC).date(),
                        tenant_id=ctx.tenant_id,
                        org_id=ctx.org_id,
                        user_id=ctx.user_id,
                        model_id=model_id,
                        tokens_in=row.prompt_tokens,
                        tokens_out=row.completion_tokens,
                        cost_usd=cost or Decimal(0),
                    )
                ],
            )
            await link_usage(db, ctx.tenant_id, [event], event)
        await db.commit()

    return settle
