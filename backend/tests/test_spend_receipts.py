"""Physical call receipts from provider metadata and interrupted stream tails."""

import asyncio
import logging
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, LLMResult

from app.agent_runtime.agent_stream_hooks import _hook_ctx_for_agent
from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.spend_callback import SpendCallback
from app.hooks.builtin import spend_hook
from app.services.spend_writer import collect_run_spend
from tests.authz.unit_scope_fixture import unit_context
from tests.test_spend_recovery import charge, totals, writer

USAGE = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}


async def _callback(monkeypatch: pytest.MonkeyPatch, user: UUID | None = None) -> SpendCallback:
    user = user or uuid4()
    cfg = AgentConfig(
        "openai_compatible",
        "priced",
        None,
        None,
        "",
        [],
        "test",
        org_context=unit_context(user),
        user_id=str(user),
        cost_per_input_token=0.05,
        cost_per_output_token=0.05,
    )
    ctx = _hook_ctx_for_agent(cfg)
    assert ctx is not None
    monkeypatch.setattr(spend_hook, "spend_queue", writer())
    await spend_hook.SpendHook().async_pre_call_hook(ctx)
    return SpendCallback(cfg, {}, RunMetricsAccumulator(started_at=None), ctx=ctx)


@pytest.mark.parametrize("source", ["result", "response", "generation", "error", "chunk"])
async def test_one_charge_per_physical_call(monkeypatch: pytest.MonkeyPatch, source: str) -> None:
    cb = await _callback(monkeypatch)
    run = uuid4()
    await cb.on_chat_model_start({}, [[]], run_id=run)
    msg = AIMessage(content="", tool_calls=[{"id": "t", "name": "task", "args": {}}])
    gen = ChatGeneration(message=msg)
    response = LLMResult(generations=[[gen]])
    if source == "response":
        gen.message.response_metadata = {"usage": USAGE}
    elif source == "generation":
        gen.generation_info = {"token_usage": USAGE}
    elif source == "chunk":
        await cb.on_llm_new_token(
            "",
            run_id=run,
            chunk=ChatGenerationChunk(
                message=AIMessageChunk(content=""), generation_info={"finish_reason": "tool_calls"}
            ),
        )
        await cb.on_llm_new_token(
            "",
            run_id=run,
            chunk=ChatGenerationChunk(
                message=AIMessageChunk(
                    content="",
                    usage_metadata={"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
                )
            ),
        )
        await writer().recover()
        assert list((await totals()).values()) == [(1, 3, 2, Decimal("0.25"))]
    else:
        response.llm_output = {"token_usage": USAGE}
    if source in ("chunk", "error"):
        await cb.on_llm_error(asyncio.CancelledError(), run_id=run, response=response)
    else:
        await cb.on_llm_end(response, run_id=run)
    await writer().recover()
    assert list((await totals()).values()) == [(1, 3, 2, Decimal("0.25"))]
    await cb.on_llm_end(response, run_id=run)
    await writer().recover()
    assert list((await totals()).values()) == [(1, 3, 2, Decimal("0.25"))]
    assert cb.metrics and len(cb.metrics.snapshot().model_charges) == 1
    snapshot = cb.metrics.snapshot()
    assert (snapshot.prompt_tokens, snapshot.completion_tokens, snapshot.estimated_cost) == (
        3,
        2,
        0.25,
    )


async def test_missing_or_partial_usage_is_not_a_bill(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cb = await _callback(monkeypatch)
    caplog.set_level(logging.INFO)
    for cancelled in [False, True]:
        run = uuid4()
        await cb.on_chat_model_start({}, [[]], run_id=run)
        if cancelled:
            await cb.on_llm_new_token(
                "private",
                run_id=run,
                chunk=ChatGenerationChunk(
                    message=AIMessageChunk(
                        content="private",
                        usage_metadata={"input_tokens": 3, "output_tokens": 0, "total_tokens": 3},
                    )
                ),
            )
            await cb.on_llm_error(asyncio.CancelledError("private"), run_id=run)
        else:
            await cb.on_llm_end(
                LLMResult(generations=[[ChatGeneration(message=AIMessage(content="private"))]]),
                run_id=run,
            )
        key = uuid5(run, "moldy/spend/0")
        assert f"event_id={key} state=started" in caplog.text
        state = "cancelled" if cancelled else "unreported"
        assert f"event_id={key} state={state}" in caplog.text
    assert "private" not in caplog.text
    assert cb.metrics and not cb.metrics.snapshot().usage_complete
    await writer().recover()
    assert await totals() == {}


async def test_unattributed_batch_total_is_not_copied_into_each_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cb = await _callback(monkeypatch)
    gen = ChatGeneration(message=AIMessage(content=""))
    await cb.on_llm_end(
        LLMResult(generations=[[gen], [gen]], llm_output={"token_usage": USAGE}), run_id=uuid4()
    )
    await writer().recover()
    assert await totals() == {}


@pytest.mark.parametrize("lost", ["primary", "replica"])
async def test_independent_store_recovers_after_volume_loss(tmp_path: Path, lost: str) -> None:
    q = writer()
    q.journal_dir = tmp_path / "primary"
    q.replica_dir = tmp_path / "replica"
    entry = charge()
    with collect_run_spend(entry.tenant_id, []):
        await q.add(entry)
        other = writer()
        other.journal_dir = tmp_path / "replica"
        await other.recover()
        assert await totals() == {}
    for p in (tmp_path / lost).glob("*.spend"):
        p.unlink()
    fresh = writer()
    fresh.journal_dir = tmp_path / "primary"
    fresh.replica_dir = tmp_path / "replica"
    await fresh.recover()
    await fresh.recover()
    assert await totals() == {entry.user_id: (1, 3, 2, Decimal("0.25"))}
    assert not await asyncio.to_thread(lambda: list(tmp_path.rglob("*.spend")))


async def test_v3_finished_receipt_survives_before_llm_end(monkeypatch: pytest.MonkeyPatch) -> None:
    cb = await _callback(monkeypatch)
    run = uuid4()
    await cb.on_chat_model_start({}, [[]], run_id=run)
    for _ in range(2):
        await cb.on_stream_event(
            {
                "event": "message-finish",
                "usage": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
            },
            run_id=run,
        )
    await writer().recover()
    assert list((await totals()).values()) == [(1, 3, 2, Decimal("0.25"))]
    await cb.on_llm_end(LLMResult(generations=[], llm_output={"token_usage": USAGE}), run_id=run)
    await writer().recover()
    assert list((await totals()).values()) == [(1, 3, 2, Decimal("0.25"))]


async def test_complete_record_survives_rename_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    q = writer()
    q.journal_dir = tmp_path
    entry = charge()

    def broken(*args: object) -> None:
        raise OSError("rename failed")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", broken)
        with collect_run_spend(entry.tenant_id, []):
            await q.add(entry)
            await q.recover()
            assert await totals() == {}
    await q.recover()
    await q.recover()
    assert await totals() == {entry.user_id: (1, 3, 2, Decimal("0.25"))}


@pytest.mark.parametrize("broken", ["primary", "replica"])
async def test_damaged_store_and_offline_database_leave_one_good_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    from app.services import spend_writer

    q = writer()
    q.journal_dir = tmp_path / "primary"
    q.replica_dir = tmp_path / "replica"
    entry = charge()
    (tmp_path / broken).write_text("not a directory")

    async def offline(*args: object) -> None:
        raise ConnectionError()

    with monkeypatch.context() as patch:
        patch.setattr(spend_writer, "stage", offline)
        with pytest.raises(ConnectionError):
            await q.add(entry)
    await q.recover()
    await q.recover()
    assert await totals() == {entry.user_id: (1, 3, 2, Decimal("0.25"))}


async def test_reject_same_or_nested_store(tmp_path: Path) -> None:
    q = writer()
    q.journal_dir = tmp_path
    q.replica_dir = tmp_path / "nested"
    with pytest.raises(ValueError, match="separate"):
        await q.start()


async def test_single_terminal_frame_preserved_before_eof(monkeypatch: pytest.MonkeyPatch) -> None:
    cb = await _callback(monkeypatch)
    run = uuid4()
    await cb.on_chat_model_start({}, [[]], run_id=run)
    await cb.on_llm_new_token(
        "",
        run_id=run,
        chunk=ChatGenerationChunk(
            message=AIMessageChunk(content=""),
            generation_info={"finish_reason": "stop", "token_usage": USAGE},
        ),
    )
    await writer().recover()
    assert list((await totals()).values()) == [(1, 3, 2, Decimal("0.25"))]


async def test_incomplete_batch_does_not_invent_a_second_charge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cb = await _callback(monkeypatch)
    run = uuid4()
    await cb.on_chat_model_start({}, [[], []], run_id=run)
    await cb.on_llm_end(
        LLMResult(
            generations=[
                [
                    ChatGeneration(
                        message=AIMessage(content="", response_metadata={"token_usage": USAGE})
                    )
                ],
                [ChatGeneration(message=AIMessage(content=""))],
            ],
            llm_output={"token_usage": {"prompt_tokens": 6, "completion_tokens": 4}},
        ),
        run_id=run,
    )
    await writer().recover()
    assert list((await totals()).values()) == [(1, 3, 2, Decimal("0.25"))]
    assert cb.metrics and not cb.metrics.snapshot().usage_complete


def test_attempt_summary_distinguishes_missing_usage_from_unfinished_callbacks() -> None:
    from scripts.summarize_spend_attempts import summarize

    ids = [str(uuid4()) for _ in range(6)]

    def sample(index: int, state: str) -> str:
        return f"worker spend attempt event_id={ids[index]} state={state} private-dummy"

    log = [
        sample(0, "measured"),
        *(sample(i, "started") for i in range(5)),
        sample(0, "unreported"),
        sample(1, "cancelled"),
        sample(2, "error"),
        sample(3, "unreported"),
        sample(5, "measured"),
        "spend attempt event_id=invalid state=started",
    ]
    result = summarize([*log, *log])
    assert result == {
        "events": 6,
        "counts": {
            "started": 5,
            "missing_start": 1,
            "measured": 2,
            "cancelled": 1,
            "error": 1,
            "unreported": 1,
            "open": 1,
        },
    }
    assert summarize(log, include_unconfirmed=True)["unconfirmed"] == {
        ids[1]: "cancelled",
        ids[2]: "error",
        ids[3]: "unreported",
        ids[4]: "open",
    }


async def test_mixed_receipts_and_messages_choose_one_complete_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime.protocol_events import stored_protocol_event

    cb = await _callback(monkeypatch)
    assert cb.metrics
    for i in range(2):
        run = uuid4()
        await cb.on_chat_model_start({}, [[]], run_id=run)
        generation = ChatGeneration(message=AIMessage(content="", id=f"ai-{i}"))
        await cb.on_llm_end(
            LLMResult(generations=[[generation]], llm_output={"token_usage": USAGE}), run_id=run
        )
    message = stored_protocol_event(
        run_id="run",
        thread_id="thread",
        seq=1,
        method="messages",
        data={
            "id": "ai-1",
            "type": "ai",
            "usage_metadata": {"input_tokens": 3, "output_tokens": 2, "estimated_cost": 0.25},
        },
    )
    cb.metrics.observe(message)
    cb.metrics.observe(message)
    result = cb.metrics.finalize("completed")
    assert (result.prompt_tokens, result.completion_tokens, result.estimated_cost) == (6, 4, 0.50)
    await writer().recover()
    assert list((await totals()).values()) == [(2, 6, 4, Decimal("0.50"))]


@pytest.mark.parametrize(
    "followup",
    ["cancelled", "replay", "unreported", "paid", "live", "baseline", "fresh_values", "takeover"],
)
async def test_checkpoint_usage_is_not_a_second_charge(
    monkeypatch: pytest.MonkeyPatch, followup: str
) -> None:
    from contextlib import nullcontext

    from app.agent_runtime.agent_stream_hooks import _hook_result_from_usage
    from app.agent_runtime.langgraph_streaming import stream_agent_response_langgraph
    from app.agent_runtime.recovery_stream import RecoveryStreamCursor, continue_protocol_delivery
    from tests.agent_runtime.langgraph_streaming_fixtures import ProtocolAgent, sse_payload

    cb = await _callback(monkeypatch)
    assert cb.ctx is not None
    previous = AIMessage(
        id="old",
        content="prior answer",
        usage_metadata={"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
    )
    await cb.on_llm_end(LLMResult(generations=[[ChatGeneration(message=previous)]]), run_id=uuid4())
    await writer().recover()
    assert list((await totals()).values()) == [(1, 3, 2, Decimal("0.25"))]

    cb.sink.clear()
    cb.ctx.request_id = str(uuid4())
    history = [previous.model_dump()]
    if followup not in {"baseline", "takeover"}:
        history.append({"type": "human", "content": "follow up"})
    if followup == "fresh_values":
        history.append({**previous.model_dump(), "id": "new"})
    metrics = (
        RunMetricsAccumulator(started_at=None, baseline_message_identities=[((), "old")])
        if followup == "baseline"
        else None
    )
    events = [
        {
            "type": "event",
            "method": "values",
            "params": {"namespace": [], "data": {"messages": history}},
            "seq": 1,
        }
    ]
    if followup == "live":
        events.append(
            {
                "type": "event",
                "method": "messages",
                "params": {"namespace": [], "data": {**previous.model_dump(), "id": "new"}},
                "seq": 2,
            }
        )
    cursor = RecoveryStreamCursor.from_events("second", "two-turns", [])
    with continue_protocol_delivery(cursor) if followup == "takeover" else nullcontext():
        chunks = [
            chunk
            async for chunk in stream_agent_response_langgraph(
                ProtocolAgent(events),
                {"messages": []},
                {"configurable": {"thread_id": "two-turns"}},
                cost_per_input_token=0.05,
                cost_per_output_token=0.05,
                usage_sink=cb.sink,
                run_id="second",
                run_metrics=metrics,
            )
        ]
    assert any("prior answer" in chunk for chunk in chunks)
    if followup in {"cancelled", "paid", "unreported"}:
        run = uuid4()
        await cb.on_chat_model_start({}, [[]], run_id=run)
        if followup == "cancelled":
            await cb.on_llm_error(asyncio.CancelledError(), run_id=run)
        else:
            message = (
                previous.model_copy(update={"id": "new"})
                if followup == "paid"
                else AIMessage("no usage")
            )
            await cb.on_llm_end(
                LLMResult(generations=[[ChatGeneration(message=message)]]), run_id=run
            )
    await spend_hook.SpendHook().async_post_call_hook(cb.ctx, _hook_result_from_usage(0, cb.sink))
    await writer().recover()
    count = 2 if followup in {"live", "paid", "fresh_values"} else 1
    assert list((await totals()).values()) == [
        (count, 3 * count, 2 * count, Decimal("0.25") * count)
    ]
    payloads = [sse_payload(chunk) for chunk in chunks]
    projected = [
        event["params"]["data"]["payload"]["assistant_msg_id"]
        for event in payloads
        if event["method"] == "custom" and event["params"]["data"].get("name") == "usage"
    ]
    if followup == "takeover":
        assert projected == ["old"]
    else:
        assert projected == (["new"] if followup in {"live", "fresh_values"} else [])


@pytest.mark.parametrize(("rate", "expected"), [(None, 0.0056715), (0.0, 0.0056715), (0.01, 74.97)])
async def test_litellm_stream_cost_is_not_dropped_or_added_twice(rate, expected):
    from langchain_openai import ChatOpenAI

    from app.agent_runtime.model_factory import create_chat_model

    model = create_chat_model(
        "openai_compatible",
        "gateway-test",
        "fixture",
        "https://gateway.test/v1",
        allow_env_fallback=False,
    )
    assert isinstance(model, ChatOpenAI)
    chunk = model._convert_chunk_to_generation_chunk(  # noqa: SLF001
        {
            "choices": [],
            "usage": {
                "prompt_tokens": 7484,
                "completion_tokens": 13,
                "total_tokens": 7497,
                "cost": 0.0056715,
            },
        },
        AIMessageChunk,
        None,
    )
    assert chunk is not None
    cfg = AgentConfig(
        "openai_compatible",
        "gateway-test",
        None,
        None,
        "",
        [],
        "test",
        org_context=unit_context(uuid4()),
        cost_per_input_token=rate,
        cost_per_output_token=rate,
    )
    metrics = RunMetricsAccumulator(started_at=None)
    cb = SpendCallback(cfg, {}, metrics)
    run = uuid4()
    await cb.on_llm_new_token(
        "",
        run_id=run,
        chunk=ChatGenerationChunk(
            message=AIMessageChunk(content=""), generation_info={"finish_reason": "stop"}
        ),
    )
    await cb.on_llm_new_token("", run_id=run, chunk=chunk)
    await cb.on_llm_end(LLMResult(generations=[[chunk]]), run_id=run)
    [charge] = cb.sink["_model_charges"].values()
    assert charge.cost_usd == expected
    metrics.record_private_model_usage(
        "answer", {"usage_metadata": {"input_tokens": 7484, "output_tokens": 13}}
    )
    assert metrics.finalize("completed").estimated_cost == expected


async def test_shared_gateway_callbacks_keep_the_booked_price_without_legacy_spend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.hooks.base import ModelCharge
    from app.llm_gateway.contracts import Usage
    from app.llm_gateway.receipts import current_event, for_event

    user = uuid4()
    first, second = await _callback(monkeypatch, user), await _callback(monkeypatch, user)
    run = uuid4()
    for callback in (first, second):
        await callback.on_chat_model_start({}, [[]], run_id=run)
    event = uuid5(run, "moldy/spend/0")
    receipt = for_event(event)
    assert receipt and current_event(None) == event
    receipt.gateway = True
    receipt.usage = Usage(3, 2, cache_read=1)
    receipt.charge = ModelCharge(event, 3, 2, 0.07, gateway_booked=True)
    for callback in (first, second):
        await callback.on_llm_error(asyncio.CancelledError(), run_id=run)
        assert callback.metrics
        snapshot = callback.metrics.snapshot()
        assert snapshot.estimated_cost == 0.07
        assert snapshot.cache_read_tokens == 1
        assert snapshot.model_charges == (receipt.charge,)
    assert current_event(None) is None
    await writer().recover()
    assert await totals() == {}


async def test_a_cancelled_gateway_call_is_not_rebilled_from_the_stream_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime.agent_stream_hooks import _hook_result_from_usage
    from app.llm_gateway.receipts import event_id, for_event

    callback = await _callback(monkeypatch)
    assert callback.ctx
    run = uuid4()
    await callback.on_chat_model_start({}, [[]], run_id=run)
    receipt = for_event(event_id(run))
    assert receipt
    receipt.gateway = True
    callback.sink.update(prompt_tokens=7, completion_tokens=2, estimated_cost=0.45)
    await callback.on_llm_error(asyncio.CancelledError(), run_id=run)
    await spend_hook.SpendHook().async_post_call_hook(
        callback.ctx, _hook_result_from_usage(0, callback.sink)
    )
    await writer().recover()
    assert await totals() == {}

    legacy = uuid4()
    await callback.on_chat_model_start({}, [[]], run_id=legacy)
    await callback.on_llm_end(
        LLMResult(generations=[], llm_output={"token_usage": USAGE}), run_id=legacy
    )
    await writer().recover()
    assert list((await totals()).values()) == [(1, 3, 2, Decimal("0.25"))]
