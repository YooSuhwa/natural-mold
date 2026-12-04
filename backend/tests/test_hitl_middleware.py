"""HiTL top-level interrupt_on 회귀 가드 (ADR-012 표준 경로).

검증 대상:
- ``HumanInTheLoopMiddleware`` 를 수동 인스턴스화하지 않고 deepagents
  top-level ``interrupt_on`` 인자로 넘기는가
- 트리거(invoke) 모드에서는 미들웨어가 주입되지 않는가
- 도구별 정책(``interrupt_on`` dict)이 build_agent에 그대로 전달되는가
- 명시 dict 가 없을 때 tool risk metadata 기반 자동 정책이 동작하는가
- explicit HiTL 설정이 없어도 대화형 ask_user는 respond 정책에 포함되는가
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain.agents.middleware import HumanInTheLoopMiddleware

from app.agent_runtime.runtime.interrupts import _build_interrupt_on_policy
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.tools.ask_user import ask_user
from app.agent_runtime.tools.room_question import room_ask_user
from app.tools.risk import ToolRiskLevel, default_deepagents_interrupt_policy, risk_metadata_dict
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_conversation_gate_model import _RecordingModel


def _cfg(**overrides) -> AgentConfig:
    defaults: dict[str, object] = {
        "provider": "openai",
        "model_name": "gpt-4o",
        "api_key": None,
        "base_url": None,
        "system_prompt": "Hi",
        "tools_config": [],
        "thread_id": "t-1",
    }
    defaults.update(overrides)
    return AgentConfig(org_context=unit_context(TEST_USER_ID), **defaults)  # type: ignore[arg-type]


def _hitl_instances(middleware: list | None) -> list[HumanInTheLoopMiddleware]:
    return [m for m in (middleware or []) if isinstance(m, HumanInTheLoopMiddleware)]


def _expected_policy(*, extra: dict | None = None) -> dict:
    return {
        **default_deepagents_interrupt_policy(),
        **(extra or {}),
        "ask_user": {"allowed_decisions": ["respond"]},
    }


@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        ({}, {"allowed_decisions": ["respond"]}),
        ({"ask_user": False}, False),
        (
            {"builtin:ask_user": {"allowed_decisions": ["approve", "reject"]}},
            {"allowed_decisions": ["approve", "reject"]},
        ),
    ],
    ids=["default-respond", "explicit-disabled", "explicit-approval"],
)
def test_web_ask_user_retains_its_interrupt_policy(saved: dict, expected: object) -> None:
    configs = [{"type": "human_in_the_loop", "params": {"interrupt_on": saved}}]
    policy = _build_interrupt_on_policy(
        configs, [ask_user], include_ask_user=True, is_trigger_mode=False
    )
    assert policy is not None and policy["ask_user"] == expected
    graph = build_agent(_RecordingModel(responses=[]), [ask_user], "Web chat", interrupt_on=policy)
    assert graph.nodes["tools"].bound.tools_by_name["ask_user"] is ask_user


def test_native_room_ask_user_retains_approval_saved_by_builtin_key() -> None:
    required = {"allowed_decisions": ["approve", "reject"]}
    saved = [
        {"type": "human_in_the_loop", "params": {"interrupt_on": {"builtin:ask_user": required}}}
    ]
    policy = _build_interrupt_on_policy(
        saved, [room_ask_user], include_ask_user=True, is_trigger_mode=False
    )
    assert policy is not None and policy["ask_user"] == required


# ---------------------------------------------------------------------------
# 1. 명시 dict 제공 → top-level interrupt_on 전달
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@patch("app.agent_runtime.checkpointer.get_checkpointer")
@patch("app.agent_runtime.agent_stream_runner.stream_agent_response")
@patch("app.agent_runtime.runtime_component_builder.build_agent")
@patch("app.agent_runtime.runtime_component_builder.convert_to_langchain_messages")
@patch("app.agent_runtime.runtime_component_builder.create_chat_model")
@patch("app.agent_runtime.runtime_component_builder.create_tool_for_runtime")
async def test_hitl_policy_passed_through_top_level_when_interrupt_on_provided(
    mock_factory: MagicMock,
    mock_model_factory: MagicMock,
    mock_convert: MagicMock,
    mock_build: MagicMock,
    mock_stream: MagicMock,
    mock_checkpointer: MagicMock,
):
    """interrupt_on dict 명시 → build_agent top-level interrupt_on으로 전달."""
    from app.agent_runtime.agent_stream_runner import execute_agent_stream

    mock_model_factory.return_value = MagicMock()
    mock_convert.return_value = []
    mock_build.return_value = MagicMock()

    # send_email 도구 mock — interrupt_on 키와 일치
    fake_tool = MagicMock()
    fake_tool.name = "send_email"
    mock_factory.return_value = fake_tool

    async def fake_stream(*args, **kwargs):
        yield "done"

    mock_stream.return_value = fake_stream()

    async for _ in execute_agent_stream(
        _cfg(
            tools_config=[{"definition_key": "builtin:send_email", "name": "send_email"}],
            middleware_configs=[
                {
                    "type": "human_in_the_loop",
                    "params": {"interrupt_on": {"send_email": True}},
                }
            ],
        ),
        [],
    ):
        pass

    build_kwargs = mock_build.call_args[1]
    assert build_kwargs["interrupt_on"] == _expected_policy(extra={"send_email": True})
    assert _hitl_instances(build_kwargs["middleware"]) == []


# ---------------------------------------------------------------------------
# 2. 트리거 모드 차단
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@patch("app.agent_runtime.checkpointer.get_checkpointer")
@patch("app.agent_runtime.runtime_component_builder.build_agent")
@patch("app.agent_runtime.runtime_component_builder.convert_to_langchain_messages")
@patch("app.agent_runtime.runtime_component_builder.create_chat_model")
@patch("app.agent_runtime.runtime_component_builder.create_tool_for_runtime")
async def test_hitl_middleware_not_injected_in_trigger_mode(
    mock_factory: MagicMock,
    mock_model_factory: MagicMock,
    mock_convert: MagicMock,
    mock_build: MagicMock,
    mock_checkpointer: MagicMock,
):
    """execute_agent_invoke (is_trigger_mode=True): no HiTL middleware, nobody to ask.

    The approval policy still reaches the builder, with the unattended mode that turns it
    into BLOCKED results (or inbox waits for a schedule that chose them; 17.3).
    """
    from app.agent_runtime.agent_stream_runner import execute_agent_invoke

    mock_model_factory.return_value = MagicMock()
    mock_convert.return_value = []

    fake_tool = MagicMock()
    fake_tool.name = "send_email"
    mock_factory.return_value = fake_tool

    mock_agent = MagicMock()
    mock_agent.ainvoke = AsyncMock(return_value={"messages": [MagicMock(content="ok", type="ai")]})
    mock_build.return_value = mock_agent

    await execute_agent_invoke(
        _cfg(
            tools_config=[{"definition_key": "builtin:send_email", "name": "send_email"}],
            middleware_configs=[
                {
                    "type": "human_in_the_loop",
                    "params": {"interrupt_on": {"send_email": True}},
                }
            ],
        ),
        [],
    )

    build_kwargs = mock_build.call_args[1]
    middleware = build_kwargs["middleware"]
    assert _hitl_instances(middleware) == [], (
        "트리거 모드에서는 HumanInTheLoopMiddleware 가 주입되면 안 됨"
    )
    assert build_kwargs["unattended"] == "block"
    assert "send_email" in build_kwargs["interrupt_on"]
    assert "ask_user" not in build_kwargs["interrupt_on"]
    tool_names = [tool.name for tool in mock_build.call_args.args[1]]
    assert "ask_user" not in tool_names


# ---------------------------------------------------------------------------
# 3. 도구별 정책 그대로 전달
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@patch("app.agent_runtime.checkpointer.get_checkpointer")
@patch("app.agent_runtime.agent_stream_runner.stream_agent_response")
@patch("app.agent_runtime.runtime_component_builder.build_agent")
@patch("app.agent_runtime.runtime_component_builder.convert_to_langchain_messages")
@patch("app.agent_runtime.runtime_component_builder.create_chat_model")
@patch("app.agent_runtime.runtime_component_builder.create_tool_for_runtime")
async def test_hitl_middleware_per_tool_policy_applied(
    mock_factory: MagicMock,
    mock_model_factory: MagicMock,
    mock_convert: MagicMock,
    mock_build: MagicMock,
    mock_stream: MagicMock,
    mock_checkpointer: MagicMock,
):
    """interrupt_on dict 가 build_agent top-level 인자로 그대로 보존돼야 함."""
    from app.agent_runtime.agent_stream_runner import execute_agent_stream

    mock_model_factory.return_value = MagicMock()
    mock_convert.return_value = []
    mock_build.return_value = MagicMock()

    fake_tool = MagicMock()
    fake_tool.name = "delete_record"
    mock_factory.return_value = fake_tool

    async def fake_stream(*args, **kwargs):
        yield "done"

    mock_stream.return_value = fake_stream()

    policy = {
        "delete_record": {"allowed_decisions": ["approve", "reject"]},
        "send_email": True,
    }

    async for _ in execute_agent_stream(
        _cfg(
            tools_config=[{"definition_key": "builtin:delete_record", "name": "delete_record"}],
            middleware_configs=[{"type": "human_in_the_loop", "params": {"interrupt_on": policy}}],
        ),
        [],
    ):
        pass

    build_kwargs = mock_build.call_args[1]
    assert build_kwargs["interrupt_on"] == _expected_policy(extra=policy)
    assert _hitl_instances(build_kwargs["middleware"]) == []


# ---------------------------------------------------------------------------
# 4. risk metadata 기반 자동 추출
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@patch("app.agent_runtime.checkpointer.get_checkpointer")
@patch("app.agent_runtime.agent_stream_runner.stream_agent_response")
@patch("app.agent_runtime.runtime_component_builder.build_agent")
@patch("app.agent_runtime.runtime_component_builder.convert_to_langchain_messages")
@patch("app.agent_runtime.runtime_component_builder.create_chat_model")
@patch("app.agent_runtime.runtime_component_builder.create_tool_for_runtime")
async def test_hitl_middleware_auto_extraction_from_risk_metadata(
    mock_factory: MagicMock,
    mock_model_factory: MagicMock,
    mock_convert: MagicMock,
    mock_build: MagicMock,
    mock_stream: MagicMock,
    mock_checkpointer: MagicMock,
):
    """params 에 interrupt_on 이 없으면 risk metadata가 있는 도구만 자동 추출."""
    from app.agent_runtime.agent_stream_runner import execute_agent_stream

    mock_model_factory.return_value = MagicMock()
    mock_convert.return_value = []
    mock_build.return_value = MagicMock()

    write_tool = MagicMock()
    write_tool.name = "create_calendar_event"
    write_tool.metadata = {
        "moldy_risk": risk_metadata_dict(
            ToolRiskLevel.EXTERNAL_MUTATION,
            allowed_decisions=("approve", "edit", "reject"),
            trigger_safe=False,
            reason="calendar mutation",
        )
    }
    read_tool = MagicMock()
    read_tool.name = "search_documents"
    read_tool.metadata = {"moldy_risk": risk_metadata_dict(ToolRiskLevel.READ_ONLY)}

    def factory(tc):
        return write_tool if "create" in tc["definition_key"] else read_tool

    mock_factory.side_effect = factory

    async def fake_stream(*args, **kwargs):
        yield "done"

    mock_stream.return_value = fake_stream()

    async for _ in execute_agent_stream(
        _cfg(
            tools_config=[
                {"definition_key": "builtin:create_event", "name": "create_calendar_event"},
                {"definition_key": "builtin:search", "name": "search_documents"},
            ],
            middleware_configs=[{"type": "human_in_the_loop", "params": {}}],
        ),
        [],
    ):
        pass

    build_kwargs = mock_build.call_args[1]
    assert build_kwargs["interrupt_on"] == _expected_policy(
        extra={"create_calendar_event": {"allowed_decisions": ["approve", "edit", "reject"]}}
    )
    assert _hitl_instances(build_kwargs["middleware"]) == []


# ---------------------------------------------------------------------------
# 5. ask_user 기본 respond 정책
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@patch("app.agent_runtime.checkpointer.get_checkpointer")
@patch("app.agent_runtime.agent_stream_runner.stream_agent_response")
@patch("app.agent_runtime.runtime_component_builder.build_agent")
@patch("app.agent_runtime.runtime_component_builder.convert_to_langchain_messages")
@patch("app.agent_runtime.runtime_component_builder.create_chat_model")
@patch("app.agent_runtime.runtime_component_builder.create_tool_for_runtime")
async def test_ask_user_interrupt_policy_added_without_hitl_middleware_config(
    mock_factory: MagicMock,
    mock_model_factory: MagicMock,
    mock_convert: MagicMock,
    mock_build: MagicMock,
    mock_stream: MagicMock,
    mock_checkpointer: MagicMock,
):
    """대화형 모드에서는 explicit HiTL 설정이 없어도 ask_user respond 정책 포함."""
    from app.agent_runtime.agent_stream_runner import execute_agent_stream

    mock_model_factory.return_value = MagicMock()
    mock_convert.return_value = []
    mock_build.return_value = MagicMock()

    write_tool = MagicMock()
    write_tool.name = "send_message"
    mock_factory.return_value = write_tool

    async def fake_stream(*args, **kwargs):
        yield "done"

    mock_stream.return_value = fake_stream()

    async for _ in execute_agent_stream(
        _cfg(
            tools_config=[{"definition_key": "builtin:search", "name": "search"}],
            middleware_configs=[],
        ),
        [],
    ):
        pass

    build_kwargs = mock_build.call_args[1]
    assert build_kwargs["interrupt_on"] == _expected_policy()
    assert _hitl_instances(build_kwargs["middleware"]) == []
