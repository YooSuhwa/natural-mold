from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.agent_runtime.runtime_config import AgentConfig
from app.hooks import HookResult
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID


def _cfg() -> AgentConfig:
    return AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="fake",
        model_name="fake-chat",
        api_key=None,
        base_url=None,
        system_prompt="You are helpful.",
        tools_config=[],
        thread_id="thread-runner",
    )


def _cfg_with_hooks() -> AgentConfig:
    return AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="fake",
        model_name="fake-chat",
        api_key=None,
        base_url=None,
        system_prompt="You are helpful.",
        tools_config=[],
        thread_id="thread-runner",
        user_id=str(uuid.uuid4()),
        cost_per_input_token=0.01,
        cost_per_output_token=0.02,
    )


@pytest.mark.asyncio
async def test_execute_agent_stream_langgraph_posts_usage_to_hooks(monkeypatch) -> None:
    from app.agent_runtime import langgraph_agent_stream_runner

    posted: list[HookResult] = []

    async def fake_prepare_agent(
        _cfg: AgentConfig, *, messages_history, is_trigger_mode=False, run_id
    ):
        return "agent", ["lc-message"], {"configurable": {"thread_id": "thread-runner"}}

    async def fake_stream(_agent, _input, _config, **kwargs):
        kwargs["usage_sink"].update(
            {
                "prompt_tokens": 12,
                "completion_tokens": 5,
                "estimated_cost": 0.22,
            }
        )
        yield "protocol-chunk"

    async def fake_run_pre(_ctx) -> None:
        return None

    async def fake_run_post(_ctx, result: HookResult) -> None:
        posted.append(result)

    monkeypatch.setattr(langgraph_agent_stream_runner, "_prepare_agent", fake_prepare_agent)
    monkeypatch.setattr(
        langgraph_agent_stream_runner,
        "stream_agent_response_langgraph",
        fake_stream,
    )
    monkeypatch.setattr(langgraph_agent_stream_runner.hooks, "run_pre", fake_run_pre)
    monkeypatch.setattr(langgraph_agent_stream_runner.hooks, "run_post", fake_run_post)

    chunks = [
        chunk
        async for chunk in langgraph_agent_stream_runner.execute_agent_stream_langgraph(
            _cfg_with_hooks(),
            [{"role": "user", "content": "hello"}],
            run_id="run-usage",
        )
    ]

    assert chunks == ["protocol-chunk"]
    assert posted[0].tokens_in == 12
    assert posted[0].tokens_out == 5
    assert posted[0].cost_usd == 0.22


@pytest.mark.asyncio
async def test_execute_agent_stream_langgraph_uses_prepared_messages(monkeypatch) -> None:
    from app.agent_runtime import langgraph_agent_stream_runner

    captured: dict[str, Any] = {}

    async def fake_prepare_agent(
        _cfg: AgentConfig, *, messages_history, is_trigger_mode=False, run_id
    ):
        captured["messages_history"] = messages_history
        return "agent", ["lc-message"], {"configurable": {"thread_id": "thread-runner"}}

    async def fake_stream(agent, input_, config, **kwargs):
        captured["agent"] = agent
        captured["input"] = input_
        captured["config"] = config
        captured["kwargs"] = kwargs
        yield "protocol-chunk"

    monkeypatch.setattr(langgraph_agent_stream_runner, "_prepare_agent", fake_prepare_agent)
    monkeypatch.setattr(
        langgraph_agent_stream_runner,
        "stream_agent_response_langgraph",
        fake_stream,
    )

    chunks = [
        chunk
        async for chunk in langgraph_agent_stream_runner.execute_agent_stream_langgraph(
            _cfg(),
            [{"role": "user", "content": "hello"}],
            run_id="run-1",
        )
    ]

    assert chunks == ["protocol-chunk"]
    assert captured["messages_history"] == [{"role": "user", "content": "hello"}]
    assert captured["input"] == ["lc-message"]
    assert captured["kwargs"]["run_id"] == "run-1"


@pytest.mark.asyncio
async def test_execute_agent_stream_langgraph_passes_state_dict_inputs(monkeypatch) -> None:
    from app.agent_runtime import langgraph_agent_stream_runner

    captured: dict[str, Any] = {}

    async def fake_prepare_agent(
        _cfg: AgentConfig, *, messages_history, is_trigger_mode=False, run_id
    ):
        captured["messages_history"] = messages_history
        return "agent", [], {"configurable": {"thread_id": "thread-runner"}}

    async def fake_stream(_agent, input_, _config, **_kwargs):
        captured["input"] = input_
        yield "protocol-chunk"

    monkeypatch.setattr(langgraph_agent_stream_runner, "_prepare_agent", fake_prepare_agent)
    monkeypatch.setattr(
        langgraph_agent_stream_runner,
        "stream_agent_response_langgraph",
        fake_stream,
    )

    chunks = [
        chunk
        async for chunk in langgraph_agent_stream_runner.execute_agent_stream_langgraph(
            _cfg(),
            {"messages": []},
        )
    ]

    assert chunks == ["protocol-chunk"]
    assert captured["messages_history"] == []
    assert captured["input"] == {"messages": []}


@pytest.mark.asyncio
async def test_execute_agent_stream_langgraph_passes_artifact_recorder(monkeypatch) -> None:
    from app.agent_runtime import langgraph_agent_stream_runner

    captured: dict[str, Any] = {}
    recorder = object()

    async def fake_prepare_agent(
        _cfg: AgentConfig, *, messages_history, is_trigger_mode=False, run_id
    ):
        captured["messages_history"] = messages_history
        return "agent", ["lc-message"], {"configurable": {"thread_id": "thread-runner"}}

    async def fake_stream(_agent, _input, _config, **kwargs):
        captured["kwargs"] = kwargs
        yield "protocol-chunk"

    monkeypatch.setattr(langgraph_agent_stream_runner, "_prepare_agent", fake_prepare_agent)
    monkeypatch.setattr(
        langgraph_agent_stream_runner,
        "stream_agent_response_langgraph",
        fake_stream,
    )

    chunks = [
        chunk
        async for chunk in langgraph_agent_stream_runner.execute_agent_stream_langgraph(
            _cfg(),
            [{"role": "user", "content": "hello"}],
            artifact_recorder=recorder,
            run_id="run-artifacts",
        )
    ]

    assert chunks == ["protocol-chunk"]
    assert captured["kwargs"]["artifact_recorder"] is recorder


@pytest.mark.asyncio
async def test_execute_agent_stream_langgraph_attaches_metrics_callback_and_sink(
    monkeypatch,
) -> None:
    from app.agent_runtime import langgraph_agent_stream_runner

    captured: dict[str, Any] = {}
    existing_callback = object()
    metrics = RunMetricsAccumulator(started_at=0.0)

    async def fake_prepare_agent(
        _cfg: AgentConfig, *, messages_history, is_trigger_mode=False, run_id
    ):
        return (
            "agent",
            ["lc-message"],
            {
                "configurable": {"thread_id": "thread-runner"},
                "callbacks": [existing_callback],
            },
        )

    async def fake_stream(_agent, _input, config, **kwargs):
        captured["config"] = config
        captured["kwargs"] = kwargs
        yield "protocol-chunk"

    monkeypatch.setattr(langgraph_agent_stream_runner, "_prepare_agent", fake_prepare_agent)
    monkeypatch.setattr(
        langgraph_agent_stream_runner,
        "stream_agent_response_langgraph",
        fake_stream,
    )

    chunks = [
        chunk
        async for chunk in langgraph_agent_stream_runner.execute_agent_stream_langgraph(
            _cfg(),
            [{"role": "user", "content": "hello"}],
            run_metrics=metrics,
        )
    ]

    assert chunks == ["protocol-chunk"]
    assert captured["config"]["callbacks"][0] is existing_callback
    assert len(captured["config"]["callbacks"]) >= 2
    assert captured["config"]["callbacks"][-1].__class__.__name__ == "RunMetricsCallback"
    assert captured["kwargs"]["run_metrics"] is metrics


@pytest.mark.asyncio
async def test_resume_agent_stream_langgraph_passes_command_resume(monkeypatch) -> None:
    from app.agent_runtime import langgraph_agent_stream_runner

    captured = {}

    async def fake_prepare_agent(
        _cfg: AgentConfig, *, messages_history, is_trigger_mode=False, run_id
    ):
        captured["messages_history"] = messages_history
        return "agent", [], {"configurable": {"thread_id": "thread-runner"}}

    async def fake_stream(_agent, input_, _config, **_kwargs):
        captured["input"] = input_
        yield "protocol-chunk"

    monkeypatch.setattr(langgraph_agent_stream_runner, "_prepare_agent", fake_prepare_agent)
    monkeypatch.setattr(
        langgraph_agent_stream_runner,
        "stream_agent_response_langgraph",
        fake_stream,
    )

    chunks = [
        chunk
        async for chunk in langgraph_agent_stream_runner.resume_agent_stream_langgraph(
            _cfg(),
            {"decisions": [{"type": "approve"}]},
        )
    ]

    assert chunks == ["protocol-chunk"]
    assert captured["messages_history"] == []
    assert captured["input"].resume == {"decisions": [{"type": "approve"}]}


@pytest.mark.asyncio
async def test_v1_approval_resumes_only_parent_bound_conversation(monkeypatch):
    from dataclasses import replace

    from app.agent_runtime import langgraph_agent_stream_runner as runner
    from app.agent_runtime.run_recovery_checkpoint import RecoveryCheckpointBlocked
    from app.chat_recovery.fence import RunFence, run_fence_scope

    cid = uuid.uuid4()
    fence = RunFence(
        uuid.uuid4(),
        "worker",
        1,
        uuid.uuid4(),
        unit_context(TEST_USER_ID),
        cid,
        contract_version=1,
        resume_parent=uuid.uuid4(),
        chat_resume=True,
    )
    cfg = _cfg()
    cfg.org_context = fence.tenant
    cfg.thread_id = str(cid)

    async def prepared(*args, **kwargs):
        return "graph", [], {"configurable": {"thread_id": str(cid)}}

    async def stream(agent, input_, config, **kwargs):
        assert input_.resume == {"decisions": [{"type": "reject"}]}
        yield "done"

    monkeypatch.setattr(runner, "_prepare_agent", prepared)
    monkeypatch.setattr(runner, "stream_agent_response_langgraph", stream)

    from app.chat_recovery.admitted_resume import admitted_resume

    async def resume(f):
        with (
            admitted_resume(
                fence.run_id, cfg, {"decisions": [{"type": "reject"}]}, parent=fence.resume_parent
            ),
            run_fence_scope(f),
        ):
            return [
                s
                async for s in runner.resume_agent_stream_langgraph(
                    cfg, {"decisions": [{"type": "reject"}]}, run_id=str(fence.run_id)
                )
            ]

    assert await resume(fence) == ["done"]
    for other in [
        replace(fence, run_id=uuid.uuid4()),
        replace(fence, resume_parent=None),
        replace(fence, resume_parent=uuid.uuid4()),
        replace(fence, chat_resume=False),
        replace(fence, conversation_id=uuid.uuid4()),
    ]:
        with pytest.raises(RecoveryCheckpointBlocked):
            await resume(other)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mismatch",
    [None, "thread", "run", "tenant", "org", "caller", "parent", "interrupt", "source", "version"],
)
async def test_only_admitted_chat_resume_passes_decision_under_fence(monkeypatch, mismatch):
    from dataclasses import replace

    from app.agent_runtime import langgraph_agent_stream_runner as runner
    from app.agent_runtime.run_recovery_checkpoint import RecoveryCheckpointBlocked
    from app.chat_recovery.fence import fence_for_run, run_fence_scope
    from app.models.conversation_run import ConversationRun

    cfg = _cfg()
    conversation_id = uuid.uuid4()
    cfg.thread_id = str(conversation_id)
    run = ConversationRun(
        id=uuid.uuid4(),
        conversation_id=conversation_id,
        user_id=cfg.org_context.user_id,
        tenant_id=cfg.org_context.tenant_id,
        org_id=cfg.org_context.org_id,
        worker_instance_id="worker",
        owner_generation=1,
        owner_token=uuid.uuid4(),
        source="chat" if mismatch == "source" else "resume",
        execution_contract_version=None if mismatch == "version" else 1,
        parent_run_id=None if mismatch == "parent" else uuid.uuid4(),
        interrupt_id=None if mismatch == "interrupt" else "approval",
    )
    if mismatch == "thread":
        cfg.thread_id = str(uuid.uuid4())
    if mismatch in {"tenant", "org", "caller"}:
        key = "user_id" if mismatch == "caller" else f"{mismatch}_id"
        cfg.org_context = replace(cfg.org_context, **{key: uuid.uuid4()})

    async def prepare(*args, **kwargs):
        return "agent", [], {"configurable": {"thread_id": cfg.thread_id}}

    seen = []

    async def stream(_agent, payload, _config, **kwargs):
        seen.append(payload.resume)
        yield "resumed"

    monkeypatch.setattr(runner, "_prepare_agent", prepare)
    monkeypatch.setattr(runner, "stream_agent_response_langgraph", stream)
    decision = {"decisions": [{"type": "approve"}]}
    from app.chat_recovery.admitted_resume import admitted_resume

    with (
        admitted_resume(run.id, cfg, decision, parent=run.parent_run_id),
        run_fence_scope(fence_for_run(run)),
    ):
        chunks = runner.resume_agent_stream_langgraph(
            cfg, decision, run_id=str(uuid.uuid4() if mismatch == "run" else run.id)
        )
        if mismatch:
            with pytest.raises(RecoveryCheckpointBlocked):
                await anext(chunks)
            assert not seen
        else:
            assert [chunk async for chunk in chunks] == ["resumed"]
            assert seen == [decision]
