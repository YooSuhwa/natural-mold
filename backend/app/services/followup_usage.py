"""A private chat's optional suggestion is a separate physical model call."""

from __future__ import annotations

import logging
from decimal import Decimal
from uuid import UUID, uuid5

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_usage_normalization import (
    InputRate,
    UsageCandidate,
    usage_candidate_from_mapping,
)
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.models.conversation_run import ConversationRun
from app.models.model import Model
from app.services.system_credential_resolver import ResolvedSystemModel
from app.tenancy.limits import Subject, UsageLimits

logger = logging.getLogger(__name__)
_KEY = "followup_suggestion"


async def latest_turn(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, *, lock: bool = False
) -> ConversationRun | None:
    query = (
        select(ConversationRun)
        .where(
            ConversationRun.conversation_id == conversation_id,
            private_scope_predicate(ConversationRun, context),
        )
        .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
        .limit(1)
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    run = await db.scalar(query)
    if (
        run is None
        or run.status != "completed"
        or run.is_active
        or run.run_source != "CHAT"
        or run.invoker_type != "user"
        or _KEY in (run.metadata_json or {})
    ):
        return None
    return run


async def system_catalog_model(
    db: AsyncSession, context: OrgContext, resolved: ResolvedSystemModel
) -> Model | None:
    from app.llm_gateway import credentials

    return await credentials.system_catalog_model(db, context.tenant_id, resolved)


async def claim_suggestion(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, run_id: UUID
) -> bool:
    run = await latest_turn(db, context, conversation_id, lock=True)
    if run is None or run.id != run_id:
        return False
    await UsageLimits.check(
        db, Subject(context.tenant_id, context.org_id, context.user_id, run.agent_id)
    )
    won = await db.scalar(
        update(ConversationRun)
        .where(
            ConversationRun.id == run_id,
            private_scope_predicate(ConversationRun, context),
            ConversationRun.metadata_json[_KEY].as_string().is_(None),
        )
        .values(metadata_json={**(run.metadata_json or {}), _KEY: "pending"})
        .returning(ConversationRun.id)
    )
    await db.commit()
    if won is not None:
        logger.info("spend attempt event_id=%s state=started source=followup", uuid5(run_id, _KEY))
    return won is not None


def system_model_usage(result: object, model: Model | None) -> UsageCandidate | None:
    metadata = getattr(result, "response_metadata", None)
    for source in (
        getattr(result, "usage_metadata", None),
        metadata.get("token_usage") if isinstance(metadata, dict) else None,
        metadata.get("usage") if isinstance(metadata, dict) else None,
    ):
        candidate = usage_candidate_from_mapping(
            {"usage": source},
            bounded_usage=True,
            cost_per_input_token=InputRate.of(
                model.cost_per_input_token,
                cache_read=model.cost_per_cache_read_token,
                cache_write=model.cost_per_cache_write_token,
            )
            if model
            else None,
            cost_per_output_token=float(model.cost_per_output_token)
            if model and model.cost_per_output_token is not None
            else None,
        )
        if candidate:
            return candidate
    return None


async def settle_suggestion(
    db: AsyncSession,
    context: OrgContext,
    run_id: UUID,
    model: Model | None,
    result: object,
    gateway_cost: Decimal | None,
) -> None:
    run = await db.scalar(
        select(ConversationRun)
        .where(
            ConversationRun.id == run_id,
            private_scope_predicate(ConversationRun, context),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if run is None or (run.metadata_json or {}).get(_KEY) != "pending":
        return
    usage = system_model_usage(result, model)
    event_id = uuid5(run_id, _KEY)
    cost = gateway_cost if gateway_cost is not None else usage and usage["estimated_cost"]
    run.metadata_json = {**(run.metadata_json or {}), _KEY: "settled" if usage else "unmeasured"}
    await db.commit()
    if usage:
        logger.info(
            "spend attempt event_id=%s state=measured source=followup priced=%s",
            event_id,
            cost is not None,
        )
    else:
        logger.warning("spend attempt event_id=%s state=unreported source=followup", event_id)
