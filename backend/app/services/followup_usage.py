"""A private chat's optional suggestion is a separate physical model call."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid5

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_usage_normalization import (
    UsageCandidate,
    usage_candidate_from_mapping,
)
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.models.conversation_run import ConversationRun
from app.models.model import Model
from app.models.token_usage import TokenUsage
from app.services.spend_events import link_usage
from app.services.spend_flush import write_daily_spend
from app.services.spend_writer import SpendEntry
from app.services.system_credential_resolver import ResolvedSystemModel
from app.tenancy.attribution import usage_columns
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
    """Only an unambiguous catalog match can supply rates and model attribution."""
    rows = (
        await db.scalars(
            select(Model)
            .where(
                Model.provider == resolved.provider,
                Model.model_name == resolved.model_name,
                Model.kind == "chat",
                Model.base_url == resolved.base_url,
                Model.tenant_id == (context.tenant_id if resolved.tenant_credential else None),
            )
            .limit(2)
        )
    ).all()
    return rows[0] if len(rows) == 1 else None


async def claim_suggestion(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, run_id: UUID
) -> bool:
    # Recheck the tip after reading the checkpoint. Never hold locks over network I/O.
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
            cost_per_input_token=float(model.cost_per_input_token)
            if model and model.cost_per_input_token is not None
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
    resolved: ResolvedSystemModel,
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
    price = usage["estimated_cost"] if usage else None
    # A gateway can report a total even when the seed has placeholder zero rates.
    cost = Decimal(str(price)) if price is not None else None
    if gateway_cost is not None and not cost:
        cost = gateway_cost
    run.metadata_json = {**(run.metadata_json or {}), _KEY: "settled" if usage else "unmeasured"}
    if usage or cost is not None:
        prompt = usage["prompt_tokens"] if usage else 0
        completion = usage["completion_tokens"] if usage else 0
        attribution = usage_columns(run)
        attribution["credential_subject_user_id"] = None
        db.add(
            TokenUsage(
                id=event_id,
                auxiliary_run_id=run_id,
                conversation_id=run.conversation_id,
                agent_id=run.agent_id,
                model_name=resolved.model_name[:100],
                llm_credential_scope="tenant" if resolved.tenant_credential else None,
                prompt_tokens=prompt,
                completion_tokens=completion,
                total_tokens=prompt + completion,
                estimated_cost=cost,
                **attribution,
            )
        )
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
                    event_id=event_id,
                    date=datetime.now(UTC).date(),
                    tenant_id=context.tenant_id,
                    org_id=context.org_id,
                    user_id=context.user_id,
                    agent_id=run.agent_id,
                    model_id=model_id,
                    tokens_in=prompt,
                    tokens_out=completion,
                    cost_usd=cost or Decimal(0),
                )
            ],
        )
        await link_usage(db, context.tenant_id, [event_id], event_id)
    await db.commit()
    if usage:
        logger.info(
            "spend attempt event_id=%s state=measured source=followup priced=%s",
            event_id,
            cost is not None,
        )
    else:
        logger.warning("spend attempt event_id=%s state=unreported source=followup", event_id)
