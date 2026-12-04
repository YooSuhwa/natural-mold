from __future__ import annotations

import uuid
from decimal import Decimal

from pydantic import BaseModel


class RoomUsageResponse(BaseModel):
    """The viewer's own bills in one room, including costs awaiting reconciliation."""

    priced_usd: Decimal
    unpriced_count: int
    pending_count: int
    total_tokens: int


class TokenUsageResponse(BaseModel):
    agent_id: uuid.UUID
    period: str
    total_tokens: int
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_usd: Decimal

    model_config = {"from_attributes": True}


class AgentUsageRow(BaseModel):
    agent_id: uuid.UUID
    agent_name: str
    total_tokens: int
    estimated_cost: Decimal


class UsageSummaryResponse(BaseModel):
    period: str
    total_tokens: int
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_usd: Decimal
    by_agent: list[AgentUsageRow]
