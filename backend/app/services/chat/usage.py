"""Token usage persistence and model pricing lookup.

BE-S1 split from ``app.services.chat_service`` — pure move, no behavior
change. The ``_select`` alias is kept from the original deferred import so
the moved body stays byte-identical.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from decimal import Decimal
from typing import NamedTuple

from sqlalchemy import select as _select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_usage_normalization import InputRate
from app.authz.conversation_run_scope import (
    settled_answer_charge_predicate,
    settled_chat_charge_predicate,
)
from app.llm_gateway.receipts import event_of_answer
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.message_event import MessageEvent
from app.models.model import Model
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from app.schemas.conversation import MessageResponse, TokenUsageBreakdown


class _Charge(NamedTuple):
    tokens_in: int | None
    tokens_out: int | None
    cost: Decimal | None
    source: str | None

    @classmethod
    def total(cls, charges: Sequence[_Charge]) -> _Charge:
        return cls(
            sum(charge.tokens_in or 0 for charge in charges),
            sum(charge.tokens_out or 0 for charge in charges),
            sum((charge.cost or Decimal(0) for charge in charges), Decimal(0)),
            charges[0].source,
        )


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


def _show_charge(usage: TokenUsageBreakdown, cost: Decimal | None, source: str | None) -> None:
    """Zero without a source comes from an older receipt whose price may have been unknown."""
    if cost or source:
        usage.estimated_cost = float(cost or 0) if cost or source != "unknown" else None


async def restore_settled_costs(
    db: AsyncSession, conversation: Conversation, messages: list[MessageResponse]
) -> None:
    """Show what each answer was charged. An answer without a charge of its own keeps its price."""
    named: dict[uuid.UUID, TokenUsageBreakdown] = {}
    unnamed: dict[str, TokenUsageBreakdown] = {}
    for msg in messages:
        if msg.role == "assistant" and msg.usage is not None:
            if receipt := event_of_answer(msg.runtime_message_id):
                named[receipt] = msg.usage
            else:
                unnamed[str(msg.id)] = msg.usage
    if named:
        charges = await db.execute(
            _select(SpendEvent.event_id, SpendEvent.cost_usd, SpendEvent.cost_source).where(
                settled_answer_charge_predicate(conversation, named)
            )
        )
        for receipt, cost, source in charges:
            _show_charge(named[receipt], cost, source)
    if unnamed:
        await _restore_by_tokens(db, conversation, unnamed, set(named))


async def _restore_by_tokens(
    db: AsyncSession,
    conversation: Conversation,
    answers: Mapping[str, TokenUsageBreakdown],
    taken: Collection[uuid.UUID],
) -> None:
    """An id from elsewhere names no charge. Its run must have as many charges as answers
    with these tokens, all of one amount, or the answer must have the tokens of the whole run."""
    rows = await db.execute(
        _select(
            TokenUsage.run_id,
            SpendEvent.event_id,
            SpendEvent.tokens_in,
            SpendEvent.tokens_out,
            SpendEvent.cost_usd,
            SpendEvent.cost_source,
        )
        .join(SpendEvent, SpendEvent.usage_id == TokenUsage.id)
        .where(settled_chat_charge_predicate(conversation))
    )
    runs: dict[str, list[_Charge]] = defaultdict(list)
    for run, receipt, *charge in rows:
        if receipt not in taken:
            runs[str(run)].append(_Charge(*charge))
    if not runs:
        return
    links = await db.execute(
        _select(MessageEvent.assistant_msg_id, MessageEvent.linked_message_ids).where(
            MessageEvent.conversation_id == conversation.id
        )
    )
    by_run: dict[tuple[str, int, int], set[str]] = defaultdict(set)
    for run_id, ids in links:
        for mid in ids or []:
            usage = answers.get(mid) if isinstance(mid, str) else None
            if usage:
                by_run[run_id, usage.prompt_tokens, usage.completion_tokens].add(mid)
    candidates: dict[str, list[_Charge]] = defaultdict(list)
    for (run_id, prompt, completion), ids in by_run.items():
        charges = runs[run_id]
        whole = [_Charge.total(charges)] if len(charges) > 1 else []
        size = prompt, completion
        same = [c for c in (*charges, *whole) if (c.tokens_in, c.tokens_out) == size]
        if len(ids) == len(same) and len({(c.cost, c.source) for c in same}) == 1:
            for mid in ids:
                candidates[mid].append(same[0])
    for mid, charges in candidates.items():
        if len(charges) == 1:
            _show_charge(answers[mid], charges[0].cost, charges[0].source)
