from decimal import Decimal
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_usage_normalization import (
    estimated_usage_cost,
    usage_candidate_from_mapping,
)
from app.agent_runtime.runtime.gateway_chat import chat_route
from app.agent_runtime.runtime_policy import LEGACY_RUNTIME_POLICY
from app.llm_gateway.contracts import Usage
from app.llm_gateway.ledger import price
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.model import Model
from app.services import workflow_editor_conversation
from app.services.system_credential_resolver import ResolvedSystemModel
from tests.authz.e07_support import foreign_tenant
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, seed_agent


@pytest.mark.parametrize(
    ("company_rates", "expected", "cached"),
    [
        pytest.param([], 0.27, 0.19, id="platform"),
        pytest.param([("0.02", "0.03")], 0.49, 0.33, id="company"),
        pytest.param([("0", "0")], 0.0, 0.0, id="free"),
        pytest.param([("0.01", None)], None, None, id="incomplete"),
        pytest.param([("0.01", "0.02"), ("0.02", "0.03")], None, None, id="ambiguous"),
    ],
)
async def test_workflow_chat_prices_the_selected_system_model(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    company_rates: list[tuple[str, str | None]],
    expected: float | None,
    cached: float | None,
) -> None:
    await seed_agent(db)
    await db.commit()
    workflow = await client.post("/api/workflows", json={"name": "편집 비용"})
    assert workflow.status_code == 201
    binding = await client.put(f"/api/workflows/{workflow.json()['id']}/assist/conversation")
    assert binding.status_code == 200
    chat = await db.get_one(Conversation, UUID(binding.json()["conversation_id"]))
    agent = await db.get_one(Agent, chat.agent_id)
    model = ResolvedSystemModel("openai", "workflow-chat", None, None)

    async def resolve(_db: AsyncSession, role: str, *, tenant_id: UUID) -> ResolvedSystemModel:
        assert role == "text_primary" and tenant_id == TEST_TENANT_ID
        return model

    monkeypatch.setattr(workflow_editor_conversation, "resolve_system_model", resolve)
    for tenant, provider, rate_in, rate_out in [
        (None, model.provider, "0.01", "0.02"),
        (await foreign_tenant(db), model.provider, "0.50", "0.50"),
        (TEST_TENANT_ID, "openrouter", "0.90", "0.90"),
        *((TEST_TENANT_ID, model.provider, left, right) for left, right in company_rates),
    ]:
        db.add(
            Model(
                tenant_id=tenant,
                provider=provider,
                model_name=model.model_name,
                display_name="편집용 모델",
                cost_per_input_token=Decimal(rate_in),
                cost_per_output_token=Decimal(rate_out) if rate_out is not None else None,
                cost_per_cache_read_token=Decimal(rate_in) * Decimal("0.1"),
                cost_per_cache_write_token=Decimal(rate_in) * Decimal("1.25"),
            )
        )
    await db.commit()
    config = await workflow_editor_conversation.resolve_workflow_editor(
        db, chat, agent, unit_context(TEST_USER_ID), LEGACY_RUNTIME_POLICY, checkpoint_id=None
    )
    input_rate, output_rate = config.stream_token_rates
    assert (
        estimated_usage_cost(
            {},
            prompt_tokens=17,
            completion_tokens=5,
            cost_per_input_token=input_rate,
            cost_per_output_token=output_rate,
        )
        == expected
    )
    shown = usage_candidate_from_mapping(
        {
            "usage_metadata": {
                "input_tokens": 17,
                "output_tokens": 5,
                "input_token_details": {"cache_read": 10, "cache_creation": 4},
            }
        },
        cost_per_input_token=input_rate,
        cost_per_output_token=output_rate,
    )
    assert shown and shown["estimated_cost"] == cached
    entry = {"provider": config.provider, "model_name": config.model_name}
    booked, _ = price(chat_route(config, entry, "", primary=True), Usage(17, 5, 10, 4))
    assert float(booked) == (cached or 0)
