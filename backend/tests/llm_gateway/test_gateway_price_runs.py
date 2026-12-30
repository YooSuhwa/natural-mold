"""An answer has one price wherever it is shown: the gateway's, or else the catalog's."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import trigger_executor
from app.agent_runtime.runtime_policy import (
    ReferencePolicyV1,
    RuntimePolicyV1,
    runtime_policy_to_json,
)
from app.config import settings
from app.credentials.creation import CredentialCreation
from app.models.agent import Agent
from app.models.agent_api import AgentDeployment
from app.models.agent_trigger import AgentTrigger
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.memory import AgentMemorySettings
from app.models.model import Model
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from app.models.user import User
from app.schemas.conversation_gate import ConversationGateConfig
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.lease_provider_wire import one_wire_for_both_paths
from tests.authz.unit_scope_fixture import create_test_credential, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.llm_gateway.fakes import ANSWERS, frame
from tests.login_fixture import fixture_access
from tests.test_agent_runtime_public_api import _seed_deployed_agent_with_key
from tests.test_conversation_gate_web_input_shapes import _publish_policy
from tests.test_conversations_router import _seed_conversation
from tests.test_conversations_router import completed_local_run as completed_local_run

GATEWAY = "https://gateway.example.test/v1"
ORIGIN = {"Origin": "http://localhost:3000"}
REPORTED = 0.0123
CACHED = 0.2033
USAGE = {
    "prompt_tokens": 10_000,
    "completion_tokens": 4,
    "total_tokens": 10_004,
    "prompt_tokens_details": {"cached_tokens": 9_000, "cache_write_tokens": 500},
}


class Gateway:
    """Report the price at the end of a stream, and only in a header for a whole answer."""

    def __init__(self, price: float | None) -> None:
        self.price = price
        self.streamed: list[bool] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        streams = bool(json.loads(request.content).get("stream"))
        self.streamed.append(streams)
        if not streams:
            headers = {"x-litellm-response-cost": str(self.price)} if self.price else {}
            answer = ANSWERS["openai"]("답입니다.") | {"usage": USAGE}
            return httpx2.Response(200, headers=headers, json=answer)
        usage = USAGE | ({"cost": self.price} if self.price else {})
        ended = {"index": 0, "delta": {}, "finish_reason": "stop"}
        events = [
            frame("답입니다."),
            frame() | {"choices": [ended]},
            frame() | {"choices": [], "usage": usage},
        ]
        headers = {"content-type": "text/event-stream", "x-litellm-response-cost": "0.0"}
        text = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
        return httpx2.Response(200, headers=headers, text=text + "data: [DONE]\n\n")


@dataclass
class Site:
    client: AsyncClient
    db: AsyncSession
    agent_id: UUID
    deployment: str
    secret: str

    async def chat(self) -> Response:
        thread = await _seed_conversation(self.agent_id)
        asked = [{"id": str(uuid4()), "role": "user", "content": "오늘 할 일은?"}]
        return await self.client.post(
            f"/api/conversations/{thread}/ag-ui/runs",
            json=ag_ui_run_input(thread, messages=asked),
            headers=ORIGIN,
        )

    async def replace_model(self) -> None:
        """Give the agent a cheaper model than the one that answered."""
        async with TestSession() as db:
            cheap = Model(provider="openai", model_name="cheap", display_name="싼 모델")
            cheap.cost_per_input_token = cheap.cost_per_output_token = Decimal("0.0000001")
            db.add(cheap)
            await db.flush()
            (await db.get_one(Agent, self.agent_id)).model_id = cheap.id
            await db.commit()

    async def shown(self, text: str) -> str:
        """Everything that a reader can load afterwards, a shared link included."""
        async with TestSession() as db:
            [chat] = await db.scalars(select(Conversation))
        pages = [f"/api/conversations/{chat.id}/messages"]
        if text:
            shared = await self.client.post(f"/api/conversations/{chat.id}/share", headers=ORIGIN)
            token = shared.json()["share_token"]
            own = ("ag-ui/snapshot?display=true", "traces")
            pages += [f"/api/conversations/{chat.id}/{page}" for page in own]
            pages.append(f"/api/shares/{token}")
        for page in pages:
            loaded = await self.client.get(page)
            assert loaded.status_code == 200, page
            assert '"estimated_cost"' in loaded.text or page.endswith("/traces"), page
            text += loaded.text
        return text

    async def schedule(self) -> None:
        async with TestSession() as db:
            agent = await db.get_one(Agent, self.agent_id)
            trigger = AgentTrigger(
                org_id=agent.org_id,
                tenant_id=agent.tenant_id,
                agent_id=agent.id,
                user_id=agent.user_id,
                trigger_type="interval",
                schedule_config={"interval_minutes": 10},
                input_message="오늘 할 일은?",
                status="active",
                run_count=0,
            )
            db.add(trigger)
            await db.commit()
        await trigger_executor.execute_trigger(str(trigger.id))

    async def api(self, path: str) -> Response:
        asked = [{"role": "user", "content": "오늘 할 일은?"}]
        return await self.client.post(
            path,
            json={"agent_id": self.deployment, "input": {"messages": asked}},
            headers={"Authorization": f"Bearer {self.secret}"},
        )


@pytest.fixture
async def site(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    concurrent_sqlite_sessions: Any,
    completed_local_run: None,
) -> Site:
    for name in ("runtime_component_builder", "runtime_config"):
        monkeypatch.setattr(f"app.agent_runtime.{name}._DATA_DIR", tmp_path)
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr(trigger_executor, "async_session", TestSession)
    monkeypatch.setattr("app.agent_runtime.runtime.usage_guard.async_session", TestSession)
    monkeypatch.setattr(settings, "guardrail_pii_model_url", "")
    agent, deployment, _, secret = await _seed_deployed_agent_with_key(db)
    key = CredentialCreation("openai_compatible", "Gateway", {"api_key": "k", "base_url": GATEWAY})
    credential = await create_test_credential(db, key, unit_context(TEST_USER_ID))
    agent.llm_credential_id = credential.id
    alone = RuntimePolicyV1(version=1, reference=ReferencePolicyV1(past_conversations=False))
    agent.runtime_policy = runtime_policy_to_json(alone)
    db.add(AgentMemorySettings(agent_id=agent.id, memory_policy_override="off"))
    (await db.get_one(User, TEST_USER_ID)).is_super_user = False
    model = await db.get_one(Model, agent.model_id)
    model.provider, model.model_name, model.base_url = "openai_compatible", "m", GATEWAY
    model.cost_per_input_token = Decimal("0.0001")
    model.cost_per_output_token = Decimal("0.0002")
    model.cost_per_cache_read_token = Decimal("0.00001")
    model.cost_per_cache_write_token = Decimal("0.000125")
    model.context_window = 200_000
    await db.commit()
    client.cookies.set(settings.cookie_name_access, await fixture_access(TEST_USER_ID))
    public_id = (await db.get_one(AgentDeployment, deployment.id)).public_id
    return Site(client, db, agent.id, public_id, secret)


@pytest.mark.parametrize("leased", [False, True], ids=["ordinary", "prepared"])
@pytest.mark.parametrize("way", ["chat", "protected chat", "schedule", "api", "api stream"])
@pytest.mark.parametrize(
    ("reported", "expected"), [(REPORTED, REPORTED), (None, CACHED)], ids=["gateway", "cached"]
)
async def test_every_place_shows_the_same_price(
    site: Site,
    monkeypatch: pytest.MonkeyPatch,
    way: str,
    leased: bool,
    reported: float | None,
    expected: float,
) -> None:
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", leased)
    if way == "protected chat":
        await _publish_policy(site.db, ConversationGateConfig(web_mode="enforce"))
        await site.db.commit()
    text = ""
    with one_wire_for_both_paths(monkeypatch, gateway := Gateway(reported)):
        async with asyncio.timeout(60):
            if way == "schedule":
                await site.schedule()
            elif "chat" in way:
                text = (await site.chat()).text
                assert '"estimated_cost"' in text
            else:
                await site.api("/v1/runs/stream" if way == "api stream" else "/v1/runs/wait")
    assert gateway.streamed == [way in ("chat", "api stream")]
    await site.replace_model()
    text = await site.shown(text)
    costs = {float(cost) for cost in re.findall(r'estimated_cost": ?([\d.e-]+)', text)}
    async with TestSession() as db:
        [run] = await db.scalars(select(ConversationRun))
        [charge] = await db.scalars(select(SpendEvent))
        totals = list(await db.scalars(select(TokenUsage.estimated_cost)))
    assert run.status == "completed" and (run.llm_path == "lease") is leased
    assert costs == {expected}
    assert {float(cost or 0) for cost in (charge.cost_usd, *totals)} == {expected}
    assert len(totals) == ("chat" in way)
    assert "moldy_cost" not in text
