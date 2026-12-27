"""Only an unavailable credential permits switching routes after an authorization refusal."""

from typing import Any

import openai
import pytest
from langchain.agents import create_agent
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.llm_authz.contract import REASON, VERDICT, Refusal
from app.llm_gateway.contracts import LLMErrorKind
from app.llm_gateway.middleware import RouteFallbackMiddleware
from tests.llm_gateway.fakes import Notes, Provider, model


@pytest.mark.parametrize(
    "reason", [Refusal.CREDENTIAL, Refusal.COMPANY, Refusal.MODEL, Refusal.RUN_ENDED]
)
async def test_credential_refusal_can_use_another_route_but_policy_refusal_stops(
    monkeypatch: pytest.MonkeyPatch, reason: Refusal
) -> None:
    headers = {VERDICT: "denied", REASON: reason.value}
    wire = Provider(403, "두 번째 모델의 응답", headers=headers).install(monkeypatch)
    notes = Notes()
    middleware: list[Any] = [RouteFallbackMiddleware([model("anthropic", notes)])]
    agent = create_agent(
        model("openai", notes), checkpointer=InMemorySaver(), middleware=middleware
    )
    attempt = agent.ainvoke(
        {"messages": [HumanMessage(content="안녕하세요")]},
        config={"configurable": {"thread_id": "credential-fallback"}},
        durability="sync",
    )
    if reason is Refusal.CREDENTIAL:
        result = await attempt
        assert result["messages"][-1].text == "두 번째 모델의 응답"
        assert wire.hosts == ["openai.example.test", "anthropic.example.test"]
        assert notes.opened == [("openai", 1, 1), ("anthropic", 1, 2)]
        assert notes.closed[-1].state == "success"
        expected = LLMErrorKind.AUTH
    else:
        with pytest.raises(openai.PermissionDeniedError):
            await attempt
        assert wire.hosts == ["openai.example.test"]
        assert notes.opened == [("openai", 1, 1)]
        expected = LLMErrorKind.DENIED
    failure = notes.closed[0].failure
    assert failure and failure.kind is expected and failure.sent == "no"
    assert notes.closed[0].usage is None
