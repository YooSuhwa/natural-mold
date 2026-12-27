"""Tests for app.agent_runtime.assistant.assistant_agent — build + prompt loading."""

from __future__ import annotations

from collections.abc import Callable
from unittest.mock import MagicMock, patch

import pytest

from tests.authz.unit_scope_fixture import unit_context


async def _open_gate(*_args: object, saver: Callable[[], object]) -> object:
    """Mocked DB has no agent row; the I-06 thread gate is covered in tests/authz."""
    return saver()


def test_load_system_prompt_from_file(tmp_path):
    """_load_system_prompt reads file and returns content."""
    import app.agent_runtime.assistant.assistant_agent as mod

    mod._load_system_prompt.cache_clear()

    prompt_file = tmp_path / "test_prompt.md"
    prompt_file.write_text("You are a test assistant.", encoding="utf-8")

    with patch.object(mod, "_PROMPT_PATH", prompt_file):
        result = mod._load_system_prompt()

    assert result == "You are a test assistant."
    mod._load_system_prompt.cache_clear()


def test_load_system_prompt_fallback(tmp_path):
    """When prompt file doesn't exist, returns fallback string."""
    import app.agent_runtime.assistant.assistant_agent as mod

    mod._load_system_prompt.cache_clear()

    nonexistent = tmp_path / "nonexistent.md"

    with patch.object(mod, "_PROMPT_PATH", nonexistent):
        result = mod._load_system_prompt()

    assert "Moldy Agent Assistant" in result
    assert "VERIFY" in result
    mod._load_system_prompt.cache_clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("gateway", [True, False], ids=["default", "legacy"])
async def test_build_assistant_agent_requires_approval_for_write_tools_only(
    db, monkeypatch, gateway
):
    """Assistant DB-mutating tools must go through Deep Agents HITL approval."""
    import uuid
    from unittest.mock import AsyncMock

    import app.agent_runtime.assistant.assistant_agent as mod
    from app.llm_gateway.contracts import CallSpec, Route

    if not gateway:
        monkeypatch.setattr(mod.settings, "llm_gateway_callers", "")
    context = unit_context(uuid.uuid4())
    agent_id = uuid.uuid4()
    read_tool = MagicMock()
    read_tool.name = "get_agent_config"
    write_tool = MagicMock()
    write_tool.name = "add_subagent_to_agent"
    clarify_tool = MagicMock()
    clarify_tool.name = "ask_clarifying_question"
    captured: dict = {}

    from app.services.system_credential_resolver import ResolvedSystemModel

    resolved = ResolvedSystemModel(
        provider="openai",
        model_name="gpt-4o",
        api_key="sk-test",
        base_url=None,
    )

    def fake_build_agent(**kwargs):
        captured.update(kwargs)
        return object()

    with (
        patch.object(mod, "_load_system_prompt", return_value="Test prompt"),
        patch.object(mod, "resolve_system_model", AsyncMock(return_value=resolved)),
        patch.object(mod, "get_agent_with_eager_load", AsyncMock(return_value=MagicMock())),
        patch.object(mod, "role_model") as gateway_model,
        patch.object(mod, "create_chat_model") as legacy_model,
        patch.object(mod, "build_read_tools", return_value=[read_tool]),
        patch.object(mod, "build_write_tools", return_value=[write_tool]),
        patch.object(mod, "build_clarify_tools", return_value=[clarify_tool]),
        patch.object(mod, "get_checkpointer", return_value=MagicMock()),
        patch.object(mod, "assistant_checkpointer", _open_gate),
        patch.object(mod, "build_agent", fake_build_agent),
    ):
        await mod.build_assistant_agent(db, agent_id, context, "thread-1")

    if gateway:
        gateway_model.assert_called_with(
            CallSpec("assistant", context.tenant_id, context.org_id, context.user_id, agent_id),
            Route("openai", "gpt-4o", "sk-test"),
        )
        assert captured["model"] is gateway_model.return_value
    else:
        legacy_model.assert_called_with("openai", "gpt-4o", api_key="sk-test", base_url=None)
        assert captured["model"] is legacy_model.return_value
    assert captured["interrupt_on"] == {
        "add_subagent_to_agent": {"allowed_decisions": ["approve", "edit", "reject"]}
    }
    assert "get_agent_config" not in captured["interrupt_on"]
    assert "ask_clarifying_question" not in captured["interrupt_on"]
    from app.agent_runtime.runtime_policy import ASSISTANT_RUNTIME_POLICY

    assert captured["runtime_policy"] is ASSISTANT_RUNTIME_POLICY


@pytest.mark.asyncio
async def test_build_assistant_agent(monkeypatch):
    """build_assistant_agent wires model/tools/prompt/checkpointer into build_agent."""
    import uuid
    from unittest.mock import AsyncMock

    import app.agent_runtime.assistant.assistant_agent as mod

    mod._load_system_prompt.cache_clear()
    monkeypatch.setattr(mod.settings, "llm_gateway_callers", "")
    mock_model = MagicMock()
    mock_read_tools = [MagicMock()]
    mock_write_tools = [MagicMock()]
    mock_clarify_tools = [MagicMock()]
    mock_checkpointer = MagicMock()
    mock_compiled_graph = MagicMock()

    from app.services.system_credential_resolver import ResolvedSystemModel

    resolved = ResolvedSystemModel(
        provider="anthropic",
        model_name="claude-sonnet-4-6",
        api_key="sk-test",
        base_url=None,
    )
    with (
        patch.object(mod, "_load_system_prompt", return_value="Test prompt"),
        patch.object(mod, "resolve_system_model", AsyncMock(return_value=resolved)),
        patch.object(mod, "get_agent_with_eager_load", AsyncMock(return_value=MagicMock())),
        patch.object(mod, "create_chat_model", return_value=mock_model),
        patch.object(mod, "build_read_tools", return_value=mock_read_tools),
        patch.object(mod, "build_write_tools", return_value=mock_write_tools),
        patch.object(mod, "build_clarify_tools", return_value=mock_clarify_tools),
        patch.object(mod, "get_checkpointer", return_value=mock_checkpointer),
        patch.object(mod, "assistant_checkpointer", _open_gate),
        patch.object(mod, "build_agent", return_value=mock_compiled_graph) as mock_build,
    ):
        db = AsyncMock()
        agent_id = uuid.uuid4()
        user_id = uuid.uuid4()
        thread_id = f"assistant_{agent_id}"

        result = await mod.build_assistant_agent(db, agent_id, unit_context(user_id), thread_id)

    assert result is mock_compiled_graph
    mock_build.assert_called_once()
    call_kwargs = mock_build.call_args
    assert call_kwargs.kwargs["model"] is mock_model
    assert call_kwargs.kwargs["system_prompt"] == "Test prompt"
    assert call_kwargs.kwargs["checkpointer"] is mock_checkpointer
    assert len(call_kwargs.kwargs["tools"]) == 3

    mod._load_system_prompt.cache_clear()


@pytest.mark.asyncio
async def test_resolve_system_api_key_prefers_env():
    """ENV-supplied key wins; no DB call needed."""
    from unittest.mock import AsyncMock

    import app.services.system_credential_resolver as resolver

    db = AsyncMock()
    with patch.object(resolver, "PROVIDER_API_KEY_MAP", {"anthropic": "sk-env"}):
        key = await resolver.resolve_system_api_key(db, "anthropic")
    assert key == "sk-env"


@pytest.mark.asyncio
async def test_resolve_system_api_key_falls_back_to_system_credential():
    """ENV missing → DB system credential is decrypted and returned."""
    from unittest.mock import AsyncMock

    import app.services.system_credential_resolver as resolver

    fake_cred = MagicMock(id="cred-1", status="active", expires_on=None, data_encrypted="blob")
    with (
        patch.object(resolver, "PROVIDER_API_KEY_MAP", {}),
        patch.object(
            resolver.credential_service,
            "find_system_by_definition",
            AsyncMock(return_value=fake_cred),
        ),
        patch.object(
            resolver.credential_service,
            "decrypt_with_external",
            AsyncMock(return_value={"api_key": "sk-system"}),
        ),
    ):
        key = await resolver.resolve_system_api_key(AsyncMock(), "anthropic")
    assert key == "sk-system"


async def test_a_prompt_cut_at_the_output_limit_never_waits_for_approval():
    from uuid import uuid4

    from langchain_core.messages import AIMessage, HumanMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from app.agent_runtime.assistant.assistant_agent import compile_assistant
    from app.agent_runtime.runtime.model_response_content import OutputLimitError
    from tests.conftest import TEST_USER_ID
    from tests.test_conversation_gate_model import _RecordingModel

    def answer(prompt: str, finish_reason: str) -> AIMessage:
        args = {"new_system_prompt": prompt}
        return AIMessage(
            "",
            tool_calls=[{"name": "update_system_prompt", "args": args, "id": "call-1"}],
            response_metadata={"finish_reason": finish_reason},
        )

    whole = "당신은 봄 행사 안내원입니다. 개인정보는 묻지 않습니다."
    cut = answer("당신은 봄 행사 안내원입니다. 개인정보는", "length")
    model = _RecordingModel(responses=[cut, answer(whole, "tool_calls")])
    graph = compile_assistant(
        MagicMock(), uuid4(), unit_context(TEST_USER_ID), model, InMemorySaver()
    )
    request = {"messages": [HumanMessage("프롬프트를 새로 써 주세요.")]}
    with pytest.raises(OutputLimitError):
        await graph.ainvoke(request, {"configurable": {"thread_id": "cut"}}, durability="sync")

    assert len(model.seen) == 1

    waiting = await graph.ainvoke(
        request, {"configurable": {"thread_id": "complete"}}, durability="sync"
    )
    [interrupt] = waiting["__interrupt__"]
    [action] = interrupt.value["action_requests"]
    assert action["args"] == {"new_system_prompt": whole}
