"""Each run closes its own gateway clients on normal, partial and failed execution."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextvars import copy_context
from typing import Any
from unittest.mock import AsyncMock

import pytest
from langchain_openai import ChatOpenAI

from app.agent_runtime import agent_stream_runner as legacy
from app.agent_runtime import langgraph_agent_stream_runner as v3
from app.agent_runtime.lease_model_factory import LeaseOwnedModel
from app.agent_runtime.runtime_config import AgentConfig
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.lifetime import lifetime_active, model_lifetime, register_model
from app.llm_gateway.transports import direct
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.llm_gateway.fakes import SPEC, Notes, route


def _model() -> LeaseOwnedModel:
    return direct.chat_model(GatewayGuard.of(SPEC, route("openai"), Notes()))


def _closed(client: LeaseOwnedModel) -> bool:
    assert isinstance(client.model, ChatOpenAI)
    return client.model.root_async_client.is_closed() and client.model.root_client.is_closed()


@pytest.fixture
def cfg() -> AgentConfig:
    return AgentConfig(
        provider="openai",
        model_name="fixture",
        api_key=None,
        base_url=None,
        system_prompt="Help",
        tools_config=[],
        thread_id="thread",
        org_context=unit_context(TEST_USER_ID),
        output_schema={"type": "object"},
    )


@pytest.mark.parametrize(
    "run",
    [
        legacy.execute_agent_stream,
        legacy.resume_agent_stream,
        v3.execute_agent_stream_langgraph,
        v3.resume_agent_stream_langgraph,
    ],
)
async def test_stream_closes_its_model_when_reader_leaves(
    run: Any, cfg: AgentConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _model()

    async def chunks(*args: Any, **kwargs: Any) -> AsyncIterator[str]:
        register_model(client)
        yield "first"
        yield "second"

    monkeypatch.setattr(legacy, "_prepare_agent", AsyncMock(return_value=(None, [], {})))
    monkeypatch.setattr(legacy, "_stream_with_secrets", chunks)
    monkeypatch.setattr(v3, "_stream_langgraph_with_secrets", chunks)

    stream = run(cfg, [])
    assert await anext(stream) == "first"
    assert not _closed(client)
    await stream.aclose()
    assert _closed(client)
    assert not lifetime_active()


@pytest.mark.parametrize(
    "invoke", [legacy.execute_agent_invoke, legacy.execute_agent_invoke_structured]
)
async def test_trigger_closes_models_if_preparation_fails(
    invoke: Any, cfg: AgentConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _model()

    async def prepare(*args: Any, **kwargs: Any) -> None:
        register_model(client)
        raise ValueError("no graph")

    monkeypatch.setattr(legacy, "_prepare_agent", prepare)
    with pytest.raises(ValueError, match="no graph"):
        await invoke(cfg, [])
    assert _closed(client)
    assert not lifetime_active()


async def test_builder_node_releases_only_its_own_models() -> None:
    outer, inner = _model(), _model()
    async with model_lifetime():
        register_model(outer)
        async with model_lifetime():
            register_model(inner)
            detached = copy_context()
        assert _closed(inner)
        assert not _closed(outer)
        assert lifetime_active()
        late = _model()
        with pytest.raises(RuntimeError, match="requires an active model_lifetime"):
            detached.run(register_model, late)
        assert _closed(late)
    assert _closed(outer)
    assert not lifetime_active()
