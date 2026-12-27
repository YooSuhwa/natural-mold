"""What reaches Langfuse from a run: one trace, one priced generation and nobody's words."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from langchain_core.tools import tool
from langgraph.errors import GraphInterrupt
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_config import AgentConfig
from app.config import Settings, settings
from app.conversation_gate.policy import GatePolicy
from app.llm_gateway.contracts import Failure, NullLedger, Outcome, RouteCall, Ticket
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.transports import agentgateway
from app.models.conversation_run import ConversationRun
from app.observability import langfuse, otlp
from app.observability.langfuse_chat import RunObservations
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.llm_gateway.fakes import SPEC, Provider, frame, model, route

from .receiver import Receiver, receiving

QUESTION = "owner-only question"
RUN = str(uuid4())


@pytest.fixture
def langfuse_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[Receiver]:
    with receiving(monkeypatch) as received:
        yield received


class Booked(NullLedger):
    """A ledger that books ``amount`` for the effect, like the PostgreSQL one."""

    def __init__(self, amount: str = "0.0125") -> None:
        self.amount = Decimal(amount)

    async def close(self, call: RouteCall, ticket: Ticket, outcome: Outcome) -> Decimal | None:
        return self.amount if outcome.final else None

    async def abandon(self, call: RouteCall, failure: Failure) -> Decimal | None:
        return self.amount


def config(**values: Any) -> AgentConfig:
    return AgentConfig(
        provider="openai",
        model_name="gpt-4o-mini",
        api_key="k",
        base_url=None,
        system_prompt="s",
        tools_config=[],
        thread_id="conv-1",
        agent_id="agent-1",
        agent_name="내 비서",
        user_id=str(TEST_USER_ID),
        org_context=unit_context(TEST_USER_ID),
        **values,
    )


def run_context(source: str = "chat", *, gated: bool = False) -> langfuse.LangfuseRunContext:
    cfg = config()
    if gated:
        cfg.conversation_gate = GatePolicy(cfg.org_context.tenant_id, "enforce")
    return langfuse.build_langfuse_run_context(cfg, run_id=RUN, source=source)


@tool
def lookup_stock(place: str) -> str:
    """Look up the stock."""
    if place == "wait":
        raise GraphInterrupt()
    if place == "break":
        raise ValueError(QUESTION)
    return "owner-only result"


async def test_a_run_is_one_trace_with_one_priced_generation(
    langfuse_server: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    Provider(503, 503, "owner-only answer").install(monkeypatch)
    context = run_context()
    spec = replace(SPEC, run_id=UUID(RUN))
    chat = model("openai", Booked(), spec=spec)
    options = context.configure_config({})
    with context.activate(input_payload={"messages": [QUESTION]}):
        await chat.ainvoke(QUESTION, config=options)
        await lookup_stock.ainvoke({"place": "seoul"}, config=options)

    [root] = langfuse_server.named("agent.chat")
    [generation] = langfuse_server.named("llm.chat")
    attempts = langfuse_server.named("llm.attempt")
    [used_tool] = langfuse_server.named("tool.lookup_stock")
    assert len(langfuse_server.spans) == 6
    assert root.trace_id == otlp.trace_id_of(RUN) and root.parent_id == ""
    assert generation.parent_id == used_tool.parent_id == root.span_id
    assert {span.parent_id for span in attempts} == {generation.span_id}
    assert [root["type"], generation["type"], used_tool["type"]] == ["agent", "generation", "tool"]

    assert generation.json("cost_details") == {"total": 0.0125}
    assert generation["model.name"] == route("openai").model_name
    priced = [s for s in langfuse_server.spans if s["cost_details"] or s["usage_details"]]
    assert [span.span_id for span in priced] == [generation.span_id]
    assert [(s["metadata.http_status"], s["level"]) for s in attempts] == [
        (503, "ERROR"),
        (503, "ERROR"),
        (None, None),
    ]
    assert not [key for s in langfuse_server.spans for key in s.values if key.startswith("gen_ai")]


async def test_every_span_can_be_filtered_and_none_has_a_body(
    langfuse_server: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    Provider("owner-only answer").install(monkeypatch)
    context = run_context()
    options = context.configure_config({})
    chat = model("openai", Booked(), spec=replace(SPEC, run_id=UUID(RUN)))
    with context.activate(input_payload={"messages": [QUESTION]}, output_payload="owner-only"):
        await chat.ainvoke(QUESTION, config=options)
        with pytest.raises(ValueError, match=QUESTION):
            await lookup_stock.ainvoke({"place": "break"}, config=options)

    for span in langfuse_server.spans:
        assert span.trace_id == otlp.trace_id_of(RUN)
        assert span.values["langfuse.user.id"] == str(TEST_USER_ID)
        assert span.values["langfuse.session.id"] == "conv-1"
        assert span.values["langfuse.trace.name"] == "agent.chat"
        assert "source:chat" in span.values["langfuse.trace.tags"]
        assert span.values["langfuse.trace.metadata.moldy_run_id"] == RUN
        assert span.events == 0 and span["input"] is None and span["output"] is None
    assert langfuse_server.named("tool.lookup_stock")[0]["status_message"] == "tool_failed"
    assert b"owner-only" not in langfuse_server.bytes
    path, headers, _ = langfuse_server.posts[0]
    assert path == "/api/public/otel/v1/traces"
    assert headers["x-langfuse-ingestion-version"] == "4"
    assert base64.b64decode(headers["authorization"][6:]) == b"pk-lf-test:sk-lf-test"


@pytest.mark.parametrize("purpose", ["private_chat", "room_router"])
@pytest.mark.parametrize("inside_a_run", [False, True])
async def test_private_chat_and_room_routing_send_nothing(
    purpose: str, inside_a_run: bool, langfuse_server: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    Provider("답").install(monkeypatch)
    context = run_context() if inside_a_run else langfuse.LangfuseRunContext(enabled=False)
    chat = model("openai", Booked(), spec=replace(SPEC, purpose=purpose))
    with context.activate():
        await chat.ainvoke(QUESTION, config=context.configure_config({}))

    assert [span.name for span in langfuse_server.spans] == ["agent.chat"] * inside_a_run
    assert bool(langfuse_server.posts) is inside_a_run


async def test_a_call_outside_a_run_has_a_trace_of_its_own(
    langfuse_server: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    Provider("답").install(monkeypatch)
    spec = replace(SPEC, purpose="followup", run_id=None)
    await model("openai", Booked(), spec=spec).ainvoke(QUESTION)

    generation, attempt = langfuse_server.spans
    assert (generation.name, generation.parent_id) == ("llm.followup", "")
    assert attempt.trace_id == generation.trace_id
    assert f"tenant:{spec.tenant_id}" in attempt.values["langfuse.trace.tags"]


async def test_a_gated_conversation_hides_names_that_people_wrote(
    langfuse_server: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    Provider("답").install(monkeypatch)
    context = run_context(gated=True)
    registered = replace(route("openai"), base_url="https://openai.example.test/v1")
    chat = model("openai", Booked(), spec=replace(SPEC, run_id=UUID(RUN)), route_=registered)
    options = context.configure_config({})
    with context.activate():
        await chat.ainvoke(QUESTION, config=options)
        await lookup_stock.ainvoke({"place": "seoul"}, config=options)

    assert langfuse_server.named("llm.chat")[0]["model.name"] == "registered"
    assert langfuse_server.named("tool.call") and not langfuse_server.named("tool.lookup_stock")
    assert "내 비서".encode() not in langfuse_server.bytes


async def test_an_unsettled_call_does_not_let_langfuse_guess_a_cost(
    langfuse_server: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    Provider("답").install(monkeypatch)
    await model("openai", NullLedger()).ainvoke(QUESTION)

    generation = langfuse_server.named("llm.chat")[0]
    assert generation["usage_details"] is None and generation["cost_details"] is None
    assert generation["metadata.settled"] is False and generation["metadata.tokens_output"] > 0


async def test_a_cut_stream_and_a_failed_call_end_their_spans(
    langfuse_server: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    Provider([frame("재"), frame("고"), "[DONE]"]).install(monkeypatch)
    pieces = model("openai", Booked()).astream(QUESTION)
    await anext(pieces)
    await pieces.aclose()
    Provider(401).install(monkeypatch)
    with pytest.raises(Exception, match="busy"):
        await model("openai", Booked("0")).ainvoke(QUESTION)

    cut, failed = langfuse_server.named("llm.chat")
    assert cut["metadata.outcome"] == "cancelled" and cut["completion_start_time"]
    assert (failed["level"], failed["status_message"]) == ("ERROR", "auth")
    assert len(langfuse_server.named("llm.attempt")) == 2


@pytest.mark.parametrize(("capture", "kept"), [(False, False), (True, True)])
def test_only_a_run_that_is_not_a_conversation_may_send_its_body(
    capture: bool, kept: bool, langfuse_server: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "langfuse_capture_input_output", capture)
    for source in ("workflow", "chat"):
        with run_context(source).activate(input_payload={"note": "report", "api_key": "hidden"}):
            pass
    [workflow] = langfuse_server.named("agent.workflow")
    assert (workflow["input"] is not None) is kept
    assert langfuse_server.named("agent.chat")[0]["input"] is None
    assert b"hidden" not in langfuse_server.bytes


def test_bodies_stay_home_unless_someone_turns_them_on() -> None:
    assert Settings.model_fields["langfuse_capture_input_output"].default is False


def test_a_wait_for_approval_is_on_the_trace_of_the_run_that_went_on(
    langfuse_server: Receiver,
) -> None:
    since = datetime(2026, 12, 26, 1, 0)
    run = ConversationRun(id=uuid4(), parent_run_id=uuid4(), user_id=uuid4())
    langfuse.record_wait(run, since, since + timedelta(minutes=7))

    [span] = langfuse_server.named("approval.wait")
    assert span.trace_id == otlp.trace_id_of(str(run.id))
    assert (span.ended - span.started) / 1e9 == 420
    assert span.started / 1e9 == since.replace(tzinfo=UTC).timestamp()
    assert span["metadata.waited_run_id"] == str(run.parent_run_id)


async def test_only_a_run_that_stopped_for_a_person_counts_as_waiting(
    db: AsyncSession, langfuse_server: Receiver
) -> None:
    stopped = datetime(2026, 12, 26, 1, 0)
    values: dict[str, Any] = {
        "conversation_id": uuid4(),
        "user_id": TEST_USER_ID,
        "tenant_id": TEST_TENANT_ID,
        "org_id": TEST_ORG_ID,
        "completed_at": stopped,
    }
    parents = [
        ConversationRun(id=uuid4(), source="chat", status=status, **values)
        for status in ("interrupted", "completed")
    ]
    db.add_all(parents)
    await db.flush()
    resumed = [ConversationRun(id=uuid4(), parent_run_id=parent.id) for parent in parents]
    assert [await langfuse.waiting_since(db, run) for run in resumed] == [stopped, None]


async def test_a_tool_that_waits_for_approval_is_not_a_failure(langfuse_server: Receiver) -> None:
    context = run_context()
    with context.activate(), pytest.raises(GraphInterrupt):
        await lookup_stock.ainvoke({"place": "wait"}, config=context.configure_config({}))
    [waiting] = langfuse_server.named("tool.lookup_stock")
    assert (waiting["metadata.state"], waiting["level"]) == ("waiting", None)


def test_a_call_that_skips_the_gateway_still_has_its_generation(langfuse_server: Receiver) -> None:
    handler = RunObservations(otlp.Trace(otlp.trace_id_of(RUN)))
    asked = uuid4()
    usage = {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}
    answer = AIMessage(content="owner-only", usage_metadata=usage)
    handler.on_chat_model_start({}, [[HumanMessage(QUESTION)]], run_id=asked)
    handler.on_llm_end(LLMResult(generations=[[ChatGeneration(message=answer)]]), run_id=asked)

    [generation] = langfuse_server.named("llm.chat")
    assert generation.json("usage_details") == {"input": 3, "output": 2}
    assert generation["cost_details"] is None and generation["model.name"] is None


async def test_a_broken_langfuse_does_not_break_the_run(
    langfuse_server: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    langfuse_server.status = 400
    Provider("답").install(monkeypatch)
    context = run_context()
    with context.activate():
        answer = await model("openai", Booked()).ainvoke(
            "재고", config=context.configure_config({})
        )
    assert answer.text == "답"


async def test_the_text_of_an_exception_stays_home(langfuse_server: Receiver) -> None:
    with pytest.raises(ValueError, match=QUESTION), run_context().activate():
        raise ValueError(QUESTION)
    [root] = langfuse_server.spans
    assert root.events == 0 and QUESTION.encode() not in langfuse_server.bytes


@pytest.mark.parametrize(("purpose", "traced"), [("chat", True), ("private_chat", False)])
async def test_agentgateway_learns_the_number_of_a_traced_send_only(
    purpose: str, traced: bool, langfuse_server: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def token(call: RouteCall, ticket: Ticket) -> str:
        return "t"

    wire = Provider("답").install(monkeypatch)
    guard = GatewayGuard.of(
        replace(SPEC, purpose=purpose),
        replace(route("openai"), base_url=None),
        Booked(),
        issue_token=token,
    )
    chat = agentgateway.chat_model(guard, "http://openai.example.test").model
    await chat.ainvoke(QUESTION)

    [(_, _, headers)] = wire.sent
    sent = langfuse_server.named("llm.attempt")
    expected = f"00-{sent[0].trace_id}-{sent[0].span_id}-01" if traced else None
    assert headers.get("traceparent") == expected and bool(sent) is traced


async def test_a_trace_is_read_page_by_page(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Any] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append((request.url.path, request.url.params.get("cursor")))
        first = len(asked) == 1
        meta = {"cursor": "next"} if first else {}
        return httpx.Response(200, json={"data": [{"id": str(len(asked))}], "meta": meta})

    _serve(monkeypatch, answer)
    rows, error = await langfuse.fetch_langfuse_observations("t")
    assert error is None and rows == [{"traceId": "t", "id": "1"}, {"traceId": "t", "id": "2"}]
    assert asked == [("/api/public/v2/observations", None), ("/api/public/v2/observations", "next")]


@pytest.mark.parametrize("status", [404, 500, 501, 200])
async def test_an_old_or_broken_langfuse_falls_back_to_stored_events(
    status: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _serve(monkeypatch, lambda _: httpx.Response(status, text="not json"))
    assert await langfuse.fetch_langfuse_observations("t") == ([], langfuse.UNAVAILABLE)
    assert "sk-lf-test" not in caplog.text


def _serve(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    for name in ("public_key", "secret_key"):
        monkeypatch.setattr(settings, f"langfuse_{name}", f"{name[0]}k-lf-test")
    monkeypatch.setattr(settings, "langfuse_enabled", None)
    monkeypatch.setattr(settings, "langfuse_base_url", "https://langfuse.local")
    client = httpx.AsyncClient
    monkeypatch.setattr(
        langfuse.httpx, "AsyncClient", lambda **_: client(transport=httpx.MockTransport(answer))
    )


async def test_the_generation_cost_matches_receipts_and_attempts_of_a_recovered_run(
    db: AsyncSession, langfuse_server: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy import select

    from app.llm_gateway.contracts import CallSpec
    from app.llm_gateway.ledger import PostgresLedger
    from app.models.agent import Agent
    from app.models.execution_contract import Attempt
    from app.models.spend_event import SpendEvent
    from tests.authz.g03_support import seed_conversation
    from tests.conftest import TestSession

    chat = await seed_conversation(db)
    agent = await db.get_one(Agent, chat.agent_id)
    spec = CallSpec("chat", TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID, agent.id, UUID(RUN))
    selected = route(
        model_id=agent.model_id,
        input_price=Decimal("0.000001"),
        output_price=Decimal("0.000004"),
    )
    Provider(httpx.ReadTimeout, "owner-only answer").install(monkeypatch)
    context = run_context()
    with context.activate(input_payload={"messages": [QUESTION]}):
        answer = await model(
            "openai", PostgresLedger(TestSession), route_=selected, spec=spec
        ).ainvoke(QUESTION, config=context.configure_config({}))
    assert answer.text == "owner-only answer"
    receipts = (await db.scalars(select(SpendEvent))).all()
    assert {entry.cost_source for entry in receipts} == {"estimate", "catalog"}
    total = sum((entry.cost_usd or Decimal(0) for entry in receipts), Decimal(0))
    assert total > Decimal("0.000026")
    (generation,) = langfuse_server.named("llm.chat")
    assert Decimal(str(generation.json("cost_details")["total"])) == total
    attempts = langfuse_server.named("llm.attempt")
    recorded = await db.scalars(select(Attempt.attempt_id))
    assert {span["metadata.attempt_id"] for span in attempts} == {str(row) for row in recorded}
    assert all(span.trace_id == otlp.trace_id_of(RUN) for span in langfuse_server.spans)
    assert all(
        span.parent_id == generation.span_id and not span["cost_details"] for span in attempts
    )
    assert b"owner-only" not in langfuse_server.bytes


@pytest.mark.parametrize("purpose", ["private_chat", "room_router"])
async def test_denied_and_interrupted_private_calls_leave_no_trace_after_recovery(
    purpose: str, langfuse_server: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    import openai

    from app.agent_runtime.stream_retry_policy import PartialModelStreamError
    from app.llm_authz.contract import REASON, VERDICT, Refusal
    from tests.llm_gateway.fakes import Cut

    monkeypatch.setattr(settings, "langfuse_capture_input_output", True)
    spec = replace(SPEC, purpose=purpose)
    headers = {VERDICT: "denied", REASON: Refusal.MODEL.value}
    Provider(403, [frame("private answer"), Cut], "됐습니다", headers=headers).install(monkeypatch)
    chat = model("openai", Booked(), spec=spec)
    with pytest.raises(openai.PermissionDeniedError):
        await chat.ainvoke(QUESTION)
    stream = chat.astream(QUESTION)
    assert (await anext(stream)).text == "private answer"
    with pytest.raises(PartialModelStreamError):
        await anext(stream)
    assert (await chat.ainvoke(QUESTION)).text == "됐습니다"
    assert not langfuse_server.spans and not langfuse_server.posts


@pytest.mark.parametrize(
    ("setting", "unavailable"),
    [("langfuse_enabled", False), ("langfuse_secret_key", ""), ("langfuse_sample_rate", 0.0)],
)
async def test_resuming_tracing_does_not_export_previously_untraced_calls(
    setting: str, unavailable: object, langfuse_server: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    Provider("작업 완료").install(monkeypatch)
    chat = model("openai", Booked())
    with monkeypatch.context() as patch:
        patch.setattr(settings, setting, unavailable)
        assert (await chat.ainvoke(QUESTION)).text == "작업 완료"
        assert not langfuse_server.spans and not langfuse_server.posts
    assert (await chat.ainvoke("다시 확인")).text == "작업 완료"
    (recovered,) = langfuse_server.named("llm.chat")
    assert recovered.json("cost_details") == {"total": 0.0125}
    assert QUESTION.encode() not in langfuse_server.bytes
