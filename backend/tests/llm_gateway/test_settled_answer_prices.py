"""A loaded answer shows what it was charged, whatever model its agent has by then."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.llm_gateway.receipts import event_id
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent
from app.models.model import Model
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from app.models.user import User
from app.schemas.conversation import MessageResponse, TokenUsageBreakdown
from app.services import assistant_conversation, workflow_editor_conversation
from app.services.chat.usage import restore_settled_costs
from app.services.chat_service import create_conversation
from app.services.system_credential_resolver import ResolvedSystemModel
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.lease_provider_wire import one_wire_for_both_paths
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession, seed_agent
from tests.llm_gateway.fakes import frame
from tests.llm_gateway.test_gateway_price_runs import (
    CACHED,
    GATEWAY,
    ORIGIN,
    REPORTED,
    Gateway,
    Site,
)
from tests.llm_gateway.test_gateway_price_runs import completed_local_run as completed_local_run
from tests.llm_gateway.test_gateway_price_runs import site as site
from tests.sqlite_test_engine import engine


@contextmanager
def count_queries(*tables: str) -> Iterator[list[str]]:
    """Every read of these tables."""
    seen: list[str] = []

    def note(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if statement.startswith("SELECT") and any(table in statement for table in tables):
            seen.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", note)


def prices(text: str) -> set[float]:
    return {float(cost) for cost in re.findall(r'estimated_cost": ?([\d.e-]+)', text)}


@pytest.mark.parametrize("leased", [False, True], ids=["ordinary", "prepared"])
@pytest.mark.parametrize("kind", ["workflow", "assistant"])
@pytest.mark.parametrize(
    ("reported", "each"), [(REPORTED, REPORTED), (None, CACHED)], ids=["gateway", "cached"]
)
async def test_a_dedicated_chat_ignores_the_model_of_its_internal_agent(
    site: Site,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    leased: bool,
    reported: float | None,
    each: float,
) -> None:
    async def system_model(*_: Any, **__: Any) -> ResolvedSystemModel:
        return ResolvedSystemModel("openai_compatible", "m", "k", GATEWAY)

    monkeypatch.setattr(settings, "prepared_run_lease_enabled", leased)
    for module in (assistant_conversation, workflow_editor_conversation):
        monkeypatch.setattr(module, "resolve_system_model", system_model)
    first = Model(provider="openai", model_name="first", display_name="먼저 등록한 모델")
    first.cost_per_input_token = first.cost_per_output_token = Decimal("0.0000001")
    first.created_at = datetime(2020, 1, 1, tzinfo=UTC)
    site.db.add(first)
    await site.db.commit()
    extra: dict[str, Any] = {}
    if kind == "workflow":
        made = await site.client.post("/api/workflows", json={"name": "편집"})
        path = f"/api/workflows/{made.json()['id']}/assist/conversation"
        extra = {"forwardedProps": {"moldy": {"workflowRevision": 1}}}
    else:
        path = f"/api/agents/{site.agent_id}/assistant/conversation/settings"
    thread = (await site.client.put(path)).json()["conversation_id"]
    asked = [{"id": str(uuid4()), "role": "user", "content": "이름을 바꿔 줘"}]
    with one_wire_for_both_paths(monkeypatch, gateway := Gateway(reported)):
        live = await site.client.post(
            f"/api/conversations/{thread}/ag-ui/runs",
            json=ag_ui_run_input(thread, messages=asked, **extra),
            headers=ORIGIN,
        )
    loaded = await site.client.get(f"/api/conversations/{thread}/ag-ui/snapshot?display=true")
    [answer] = [m for m in loaded.json()["display"]["messages"] if m["role"] == "assistant"]
    async with TestSession() as db:
        [total] = await db.scalars(select(TokenUsage.estimated_cost))
        charged = sum(cost or 0 for cost in await db.scalars(select(SpendEvent.cost_usd)))
    expected = round(each * len(gateway.streamed), 8)
    assert float(charged) == float(total or 0) == answer["usage"]["estimated_cost"] == expected
    assert prices(live.text) <= {expected}
    assert prices(loaded.text) == {expected}


class Team(Gateway):
    """The first answer hands the work over, and every answer counts the same tokens."""

    def __init__(self) -> None:
        super().__init__(None)
        self.models: list[str] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        sent = json.loads(request.content)
        self.models.append(sent["model"])
        whole = super().__call__(request)
        if len(self.models) > 1:
            return whole
        [task] = [t["function"] for t in sent["tools"] if t["function"]["name"] == "task"]
        [name] = set(re.findall(r"\bagent_[0-9a-f]{8}\b", json.dumps(task)))
        args = json.dumps({"description": "나눠서 할 일", "subagent_type": name})
        call = {"index": 0, "id": "t1", "type": "function"}
        call["function"] = {"name": "task", "arguments": args}
        text = json.dumps(frame("답입니다."))
        handed = json.dumps(frame(tool_calls=[call]))
        assert text in whole.text
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=whole.text.replace(text, handed).replace('"stop"', '"tool_calls"'),
        )


@pytest.mark.parametrize("leased", [False, True], ids=["ordinary", "prepared"])
async def test_a_subagent_never_lends_its_price_to_an_answer(
    site: Site, monkeypatch: pytest.MonkeyPatch, leased: bool
) -> None:
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", leased)
    parent = await site.db.get_one(Agent, site.agent_id)
    model = await site.db.get_one(Model, parent.model_id)
    dear = Model(provider=model.provider, model_name="dear", display_name="비싼 모델")
    dear.base_url, dear.context_window = GATEWAY, 200_000
    dear.cost_per_input_token = dear.cost_per_output_token = Decimal("0.001")
    site.db.add(dear)
    await site.db.flush()
    child = Agent(
        user_id=parent.user_id,
        org_id=parent.org_id,
        tenant_id=parent.tenant_id,
        name="조사 담당",
        description="조사합니다.",
        system_prompt="조사합니다.",
        model_id=dear.id,
        llm_credential_id=parent.llm_credential_id,
        runtime_policy=parent.runtime_policy,
    )
    site.db.add(child)
    await site.db.flush()
    site.db.add(AgentSubAgentLink(parent_agent_id=parent.id, sub_agent_id=child.id))
    await site.db.commit()
    with one_wire_for_both_paths(monkeypatch, team := Team()):
        await site.chat()
    assert team.models == ["m", "dear", "m"]
    await site.replace_model()
    async with TestSession() as db:
        [chat] = await db.scalars(select(Conversation.id))
        charged = sorted(float(c or 0) for c in await db.scalars(select(SpendEvent.cost_usd)))
    assert charged == [CACHED, CACHED, 10.004]
    for page in ("messages", "ag-ui/snapshot?display=true"):
        loaded = (await site.client.get(f"/api/conversations/{chat}/{page}")).json()
        shown = loaded.get("display") or loaded
        costs = [m["usage"]["estimated_cost"] for m in shown["messages"] if m.get("usage")]
        assert costs == [CACHED, CACHED]
        assert shown["total_estimated_cost"] == pytest.approx(2 * CACHED)


type Charges = list[tuple[UUID, int, str, str | None]]
CALL, OTHER_CALL, OTHER_USER = UUID(int=1), UUID(int=2), UUID(int=3)
OWN = f"lc_run--{CALL}-0"
FOREIGN = "msg_from_the_provider"


def charge(call: UUID, cost: str, source: str | None = "catalog", tokens: int = 100):
    return event_id(call), tokens, cost, source


async def load(
    db: AsyncSession, charges: Charges, answers: list[tuple[str, int]], **change: Any
) -> list[float | None]:
    """Store the charges of one run and load its answers, each estimated at 9 dollars."""
    agent = await db.scalar(select(Agent)) or (await seed_agent(db))[2]
    scope = {"tenant_id": TEST_TENANT_ID, "org_id": TEST_ORG_ID, "agent_id": agent.id}
    chat = await create_conversation(db, agent.id, context=unit_context(TEST_USER_ID))
    run, usage = uuid4(), uuid4()
    messages = [
        MessageResponse(
            id=uuid4(),
            runtime_message_id=name,
            conversation_id=chat.id,
            role="assistant",
            content="",
            created_at=datetime.now(UTC),
            usage=TokenUsageBreakdown(
                prompt_tokens=tokens,
                completion_tokens=tokens // 25,
                cache_creation_tokens=0,
                cache_read_tokens=0,
                estimated_cost=9.0,
            ),
        )
        for name, tokens in answers
    ]
    db.add(
        ConversationRun(
            **scope,
            id=run,
            conversation_id=chat.id,
            user_id=TEST_USER_ID,
            source="chat",
            status="completed",
        )
    )
    await db.flush()
    db.add(
        TokenUsage(
            **scope,
            id=usage,
            caller_user_id=TEST_USER_ID,
            conversation_id=chat.id,
            run_id=run,
            model_name="m",
            prompt_tokens=1,
            completion_tokens=1,
            total_tokens=2,
        )
    )
    linked = [str(message.id) for message in messages]
    db.add(
        MessageEvent(
            conversation_id=chat.id,
            assistant_msg_id=str(run),
            linked_message_ids=linked,
            status="completed",
        )
    )
    settled = {"user_id": TEST_USER_ID, "usage_id": usage, "settled_at": datetime.now(UTC)}
    db.add_all(
        SpendEvent(
            **{**scope, **settled, **change},
            event_id=receipt,
            tokens_in=tokens,
            tokens_out=tokens // 25,
            cost_usd=Decimal(cost),
            cost_source=source,
        )
        for receipt, tokens, cost, source in charges
    )
    await db.commit()
    await restore_settled_costs(db, chat, messages)
    return [message.usage.estimated_cost for message in messages if message.usage]


@pytest.mark.parametrize(
    ("charges", "answers", "expected"),
    [
        pytest.param([charge(CALL, "0.5")], [(OWN, 100)], [0.5], id="its own call"),
        pytest.param([charge(CALL, "0.5", None)], [(OWN, 100)], [0.5], id="older receipt"),
        pytest.param([charge(CALL, "0")], [(OWN, 100)], [0.0], id="free"),
        pytest.param([charge(CALL, "0", "unknown")], [(OWN, 100)], [None], id="unknown price"),
        pytest.param([charge(CALL, "0", None)], [(OWN, 100)], [9.0], id="unknown source"),
        pytest.param([], [(OWN, 100)], [9.0], id="no receipt"),
        pytest.param([charge(OTHER_CALL, "0.5")], [(OWN, 100)], [9.0], id="a subagent's receipt"),
        pytest.param(
            [charge(CALL, "0.5"), charge(OTHER_CALL, "0.7")],
            [(OWN, 100), (f"lc_run--{OTHER_CALL}", 100)],
            [0.5, 0.7],
            id="two answers",
        ),
        pytest.param([charge(OTHER_CALL, "0.5")], [(FOREIGN, 100)], [0.5], id="same tokens"),
        pytest.param([charge(OTHER_CALL, "0.5")], [(FOREIGN, 90)], [9.0], id="other tokens"),
        pytest.param(
            [charge(CALL, "0.5")],
            [(OWN, 100), (FOREIGN, 100)],
            [0.5, 9.0],
            id="a receipt already shown",
        ),
        pytest.param(
            [charge(CALL, "0.5"), charge(OTHER_CALL, "0.7")],
            [(FOREIGN, 100)],
            [9.0],
            id="two receipts of one size",
        ),
        pytest.param(
            [charge(CALL, "0.5"), charge(OTHER_CALL, "0.5")],
            [(FOREIGN, 100), ("another_from_the_provider", 100)],
            [0.5, 0.5],
            id="answers of one size and price",
        ),
        pytest.param(
            [charge(CALL, "0.5"), charge(OTHER_CALL, "0.7")],
            [(FOREIGN, 100), ("another_from_the_provider", 100)],
            [9.0, 9.0],
            id="answers of one size at two prices",
        ),
        pytest.param(
            [charge(CALL, "0.5"), charge(OTHER_CALL, "0.7", tokens=50)],
            [(FOREIGN, 150)],
            [1.2],
            id="one answer to a whole run",
        ),
    ],
)
async def test_an_answer_takes_only_a_receipt_that_is_certainly_its_own(
    db: AsyncSession,
    charges: Charges,
    answers: list[tuple[str, int]],
    expected: list[float | None],
) -> None:
    assert await load(db, charges, answers) == expected


@pytest.mark.parametrize("name", [OWN, FOREIGN], ids=["own id", "foreign id"])
@pytest.mark.parametrize(
    "change", [{"settled_at": None}, {"user_id": OTHER_USER}], ids=["unsettled", "foreign"]
)
async def test_an_unsettled_or_foreign_receipt_prices_nothing(
    db: AsyncSession, name: str, change: dict[str, Any]
) -> None:
    db.add(User(id=OTHER_USER, email="other@test.com", name="Other"))
    await db.flush()
    assert await load(db, [charge(CALL, "0.5")], [(name, 100)], **change) == [9.0]


@pytest.mark.parametrize("named", [True, False], ids=["own ids", "foreign ids"])
async def test_a_long_history_takes_no_more_queries(db: AsyncSession, named: bool) -> None:
    counts = []
    for size in (1, 40):
        calls = [uuid4() for _ in range(size)]
        charges = [charge(call, "0.5", tokens=100 + n) for n, call in enumerate(calls)]
        names = [f"lc_run--{call}" if named else FOREIGN for call in calls]
        answers = [(name, 100 + n) for n, name in enumerate(names)]
        with count_queries("spend_events", "message_events") as seen:
            assert await load(db, charges, answers) == [0.5] * size
        counts.append(len(seen))
    assert counts[0] == counts[1] == (1 if named else 2)
