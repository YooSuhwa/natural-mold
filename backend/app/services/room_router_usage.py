"""Reserve and settle a router accounting event before any assignment or conversation exists."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_usage_normalization import MAX_STORED_TOKENS, storable_cost
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.models.execution_contract import ExecutionRequest
from app.models.model import Model
from app.models.room_router_call import RoomRouterCall
from app.models.room_work import RoomRequest
from app.models.token_usage import TokenUsage
from app.models.user import User
from app.services.spend_flush import write_daily_spend
from app.services.spend_writer import SpendEntry
from app.tenancy.limits import Subject, UsageLimits


async def reserve_room_router_call(
    db: AsyncSession,
    *,
    context: OrgContext,
    room_id: UUID,
    request_id: UUID,
    call_id: UUID,
    model: Model,
    credential_scope: Literal["tenant", "personal"] | None,
) -> bool:
    """Commit a winning reservation before contacting the provider. Replays return False.

    The router admission caller supplies a stable call id and an authorized model after checking
    membership and routing policy. The durable root supplies the billed user's identity.
    """
    from app.services.room_work_budget import check_router_budget

    root = await db.scalar(
        select(RoomRequest).where(
            RoomRequest.room_id == room_id,
            RoomRequest.id == request_id,
            RoomRequest.org_id == context.org_id,
            RoomRequest.tenant_id == context.tenant_id,
            RoomRequest.requester_user_id == context.user_id,
        )
    )
    if root is None:
        return False
    room = await lock_room_command(db, context, room_id)
    if room.archived_at is not None or room.deleted_at is not None:
        return False
    if await db.scalar(select(RoomRouterCall.id).where(RoomRouterCall.id == call_id)):
        return False
    catalog = await db.get(Model, model.id, populate_existing=True, with_for_update={"read": True})
    if catalog is None or catalog.tenant_id not in (None, root.tenant_id):
        return False
    await check_router_budget(db, room_id=room_id, request_id=request_id, model_id=model.id)
    await UsageLimits.check(
        db, Subject(root.tenant_id, root.org_id, root.requester_user_id, agent_id=None)
    )
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    winner = await db.scalar(
        insert(RoomRouterCall)
        .values(
            id=call_id,
            room_id=room_id,
            request_id=request_id,
            org_id=root.org_id,
            tenant_id=root.tenant_id,
            requester_user_id=root.requester_user_id,
            model_id=model.id,
            model_name=catalog.model_name[:100],
            credential_scope=credential_scope,
            input_rate=catalog.cost_per_input_token,
            output_rate=catalog.cost_per_output_token,
        )
        .on_conflict_do_nothing(index_elements=["id"])
        .returning(RoomRouterCall.id)
    )
    return winner is not None


async def settle_room_router_call(
    db: AsyncSession,
    *,
    context: OrgContext,
    room_id: UUID,
    request_id: UUID,
    call_id: UUID,
    prompt_tokens: int | None,
    completion_tokens: int | None,
) -> bool:
    """Settle an incurred call in the caller's transaction, even after membership changes."""
    measured = (
        type(prompt_tokens) is int
        and type(completion_tokens) is int
        and min(prompt_tokens, completion_tokens) >= 0
        and prompt_tokens + completion_tokens <= MAX_STORED_TOKENS
    )
    charge = await db.scalar(
        update(RoomRouterCall)
        .where(
            RoomRouterCall.id == call_id,
            RoomRouterCall.room_id == room_id,
            RoomRouterCall.request_id == request_id,
            RoomRouterCall.org_id == context.org_id,
            RoomRouterCall.tenant_id == context.tenant_id,
            RoomRouterCall.requester_user_id == context.user_id,
            RoomRouterCall.status.in_(("pending", "unmeasured") if measured else ("pending",)),
        )
        .values(status="settled" if measured else "unmeasured")
        .returning(RoomRouterCall)
    )
    if charge is None:
        return False
    if not measured or prompt_tokens is None or completion_tokens is None:
        return True
    gateway_call = await db.scalar(
        select(ExecutionRequest.request_id).where(
            ExecutionRequest.request_id == call_id,
            ExecutionRequest.tenant_id == context.tenant_id,
            ExecutionRequest.org_id == context.org_id,
            ExecutionRequest.source_kind == "llm_call",
        )
    )
    if gateway_call is not None:
        return True
    price = None
    if (charge.input_rate is not None or charge.output_rate is not None) and (
        (prompt_tokens == 0 or charge.input_rate is not None)
        and (completion_tokens == 0 or charge.output_rate is not None)
    ):
        price = (charge.input_rate or Decimal(0)) * prompt_tokens + (
            charge.output_rate or Decimal(0)
        ) * completion_tokens
        if storable_cost(float(price)) is None:
            price = None
    live_user = await db.scalar(
        select(User.id)
        .where(User.id == charge.requester_user_id)
        .with_for_update(read=True, key_share=True)
    )
    db.add(
        TokenUsage(
            id=charge.id,
            room_id=charge.room_id,
            room_request_id=charge.request_id,
            org_id=charge.org_id,
            tenant_id=charge.tenant_id,
            caller_user_id=live_user,
            run_source="CHAT",
            invoker_type="user",
            model_name=charge.model_name,
            llm_credential_scope=charge.credential_scope,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            estimated_cost=price,
        )
    )
    live_model = await db.scalar(
        select(Model.id)
        .where(Model.id == charge.model_id)
        .with_for_update(read=True, key_share=True)
    )
    await write_daily_spend(
        db,
        [
            SpendEntry(
                date=charge.created_at.date(),
                user_id=live_user,
                tenant_id=charge.tenant_id,
                org_id=charge.org_id,
                model_id=live_model,
                tokens_in=prompt_tokens,
                tokens_out=completion_tokens,
                cost_usd=price or Decimal(0),
            )
        ],
    )
    return True
