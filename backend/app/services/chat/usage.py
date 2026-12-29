"""Token usage persistence and model pricing lookup.

BE-S1 split from ``app.services.chat_service`` — pure move, no behavior
change. The ``_select`` alias is kept from the original deferred import so
the moved body stays byte-identical.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Mapping
from decimal import Decimal

from sqlalchemy import select as _select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_usage_normalization import InputRate
from app.authz.conversation_run_scope import settled_chat_charge_predicate
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.message_event import MessageEvent
from app.models.model import Model
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from app.schemas.conversation import MessageResponse


async def _resolve_agent_model_pricing(
    db: AsyncSession, conversation: Conversation
) -> tuple[float | None, float | None]:
    """W7-4 — conversation.agent.model의 ``cost_per_*_token`` 단가를 조회.

    Decimal → float 변환. Agent/Model row가 사라졌거나 단가가 NULL이면
    ``(None, None)``. 호출자(``langchain_messages_to_response``)는 None을
    받으면 ``estimated_cost``를 채우지 않는다.
    """
    result = await db.execute(
        _select(
            Model.cost_per_input_token,
            Model.cost_per_output_token,
            Model.cost_per_cache_read_token,
            Model.cost_per_cache_write_token,
        )
        .join(Agent, Agent.model_id == Model.id)
        .where(Agent.id == conversation.agent_id)
        .limit(1)
    )
    row = result.first()
    if row is None:
        return None, None
    cost_in, cost_out, cache_read, cache_write = row
    return (
        InputRate.of(cost_in, cache_read=cache_read, cache_write=cache_write),
        float(cost_out) if cost_out is not None else None,
    )


async def save_token_usage(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID | None,
    model_name: str,
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    estimated_cost: float | None = None,
    run_id: uuid.UUID | None = None,
    commit: bool = True,
    attribution: Mapping[str, object] | None = None,
) -> TokenUsage:
    values: dict[str, object] = {
        **(attribution or {}),
        "conversation_id": conversation_id,
        "agent_id": agent_id,
        "model_name": model_name,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "estimated_cost": estimated_cost,
        "run_id": run_id,
    }
    if run_id is None:
        usage = TokenUsage(**values)
        db.add(usage)
        await db.flush()
    else:
        dialect_name = db.get_bind().dialect.name
        statement = (
            postgresql_insert(TokenUsage)
            if dialect_name == "postgresql"
            else sqlite_insert(TokenUsage)
        ).values(values)
        await db.execute(statement.on_conflict_do_nothing(index_elements=["run_id"]))
        usage = (
            await db.execute(_select(TokenUsage).where(TokenUsage.run_id == run_id))
        ).scalar_one()
    if commit:
        await db.commit()
    return usage


async def restore_settled_costs(
    db: AsyncSession, conversation: Conversation, messages: list[MessageResponse]
) -> None:
    """Restore prices lost in the stream bridge only for uniquely linked physical calls."""
    missing = {
        str(msg.id): msg.usage
        for msg in messages
        if msg.role == "assistant" and msg.usage is not None and not msg.usage.estimated_cost
    }
    if not missing or conversation.source != "ui":
        return
    rows = await db.execute(
        _select(TokenUsage.run_id, SpendEvent.tokens_in, SpendEvent.tokens_out, SpendEvent.cost_usd)
        .join(SpendEvent, SpendEvent.usage_id == TokenUsage.id)
        .where(settled_chat_charge_predicate(conversation))
    )
    costs: dict[tuple[str, int | None, int | None], list[Decimal | None]] = defaultdict(list)
    for run, prompt, completion, cost in rows:
        costs[str(run), prompt, completion].append(cost)
    if not costs:
        return
    links = await db.execute(
        _select(MessageEvent.assistant_msg_id, MessageEvent.linked_message_ids).where(
            MessageEvent.conversation_id == conversation.id
        )
    )
    by_run: dict[tuple[str, int, int], list[str]] = defaultdict(list)
    for run_id, ids in links:
        for mid in ids or []:
            usage = missing.get(mid) if isinstance(mid, str) else None
            if usage:
                by_run[run_id, usage.prompt_tokens, usage.completion_tokens].append(mid)
    candidates: dict[str, list[Decimal | None]] = defaultdict(list)
    for key, ids in by_run.items():
        amounts = costs.get(key, [])
        if len(ids) == len(amounts) == 1:
            candidates[ids[0]].append(amounts[0])
    for mid, amounts in candidates.items():
        if len(amounts) == 1 and amounts[0] is not None:
            missing[mid].estimated_cost = float(amounts[0])
