from __future__ import annotations

import gzip
import logging
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import UUID

import httpx2
import openai
import pytest
from langchain_core.messages import AIMessage

from app.agent_runtime.langgraph_agent_stream_runner import execute_agent_stream_langgraph
from app.config import settings
from app.observability import langfuse, otlp
from tests.authz import prepared_entry_testkit as ekit
from tests.authz import prepared_materialization_testkit as kit
from tests.feature_setting_helpers import enable_child_instructions
from tests.llm_gateway.fakes import SPEC, Provider, model

from .receiver import Receiver, receiving
from .test_run_spans import QUESTION, RUN, Booked, lookup_stock, run_context


@pytest.fixture
def both(monkeypatch, request):
    langfuse_status, second_status = getattr(request, "param", (200, 200))
    second = Receiver(second_status)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            return None

        def do_POST(self):
            body = self.rfile.read(int(self.headers["content-length"]))
            if self.headers.get("content-encoding") == "gzip":
                body = gzip.decompress(body)
            second.posts.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
            self.send_response(second.status)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with receiving(monkeypatch, langfuse_status) as first:
        monkeypatch.setattr(
            settings, "trace_otlp_endpoint", f"http://127.0.0.1:{server.server_port}/v1/traces"
        )
        monkeypatch.setattr(
            settings, "trace_otlp_headers", "x-api-key=second,Langsmith-Project=moldy dev"
        )
        yield first, second
        otlp.flush()
    server.shutdown()
    server.server_close()


async def _run(monkeypatch) -> None:
    Provider(503, "owner-only answer").install(monkeypatch)
    context = run_context()
    chat = model("openai", Booked(), spec=replace(SPEC, run_id=UUID(RUN)))
    options = context.configure_config({})
    with context.activate(input_payload={"messages": [QUESTION]}):
        await chat.ainvoke(QUESTION, config=options)
        await lookup_stock.ainvoke({"place": "seoul"}, config=options)


async def test_the_same_trace_reaches_both_and_only_the_names_differ(both, monkeypatch) -> None:
    first, second = both
    await _run(monkeypatch)
    ids = lambda spans: {(s.trace_id, s.span_id, s.parent_id) for s in spans}  # noqa: E731
    assert len(first.spans) == 5 and ids(first.spans) == ids(second.spans)
    assert not [k for s in first.spans for k in s.values if k.startswith("gen_ai")]
    assert not [k for s in second.spans for k in s.values if k.startswith("langfuse")]
    model_name = next(s["model.name"] for s in first.named("llm.chat"))
    [chat] = second.named(f"chat {model_name}")
    [used_tool] = second.named("execute_tool lookup_stock")
    assert used_tool.values["gen_ai.tool.name"] == "lookup_stock"
    [agent] = second.named("invoke_agent 내 비서")
    assert (
        agent.values["gen_ai.agent.name"] == "내 비서"
        and agent.values["gen_ai.agent.id"] == "agent-1"
    )
    assert (
        chat.values["gen_ai.operation.name"] == "chat"
        and chat.values["gen_ai.usage.input_tokens"] > 0
    )
    assert sum("gen_ai.usage.input_tokens" in s.values for s in second.spans) == 1
    assert b"owner-only" not in second.bytes and b"owner-only" not in first.bytes
    assert second.posts[0][1]["x-api-key"] == "second" and "authorization" not in second.posts[0][1]
    assert second.posts[0][1]["langsmith-project"] == "moldy dev"


@pytest.mark.parametrize("both", [(500, 200), (200, 500)], indirect=True)
async def test_langsmith_gets_the_names_it_groups_by(both, monkeypatch) -> None:
    _, second = both
    await _run(monkeypatch)
    assert not [name for s in second.spans for name in s.values if name.startswith("langsmith")]
    second.posts.clear()
    address = settings.trace_otlp_endpoint.removesuffix("/v1/traces")
    monkeypatch.setattr(settings, "langsmith_endpoint", address)
    monkeypatch.setattr(settings, "trace_otlp_headers", "x-api-key=second")
    await _run(monkeypatch)
    assert {s.values["langsmith.metadata.thread_id"] for s in second.spans} == {"conv-1"}
    [chat] = [s for s in second.spans if s.values.get("gen_ai.operation.name") == "chat"]
    assert chat.values["gen_ai.system"] == chat.values["gen_ai.provider.name"] == "openai"


async def test_one_broken_backend_does_not_stop_the_other(both, monkeypatch) -> None:
    first, second = both
    await _run(monkeypatch)
    healthy = second if first.status == 500 else first
    assert len(healthy.spans) >= 5


async def test_the_second_destination_works_without_langfuse(both, monkeypatch) -> None:
    first, second = both
    monkeypatch.setattr(settings, "langfuse_public_key", "")
    context = run_context()
    assert context.enabled and context.trace is None and not langfuse.is_langfuse_enabled()
    await _run(monkeypatch)
    assert len(second.spans) == 5 and not first.posts


async def test_a_body_kept_in_langfuse_never_reaches_the_second(both, monkeypatch) -> None:
    first, second = both
    monkeypatch.setattr(settings, "langfuse_capture_input_output", True)
    context = run_context("trigger")
    with context.activate(
        input_payload={"messages": [QUESTION]}, output_payload="owner-only answer"
    ):
        pass
    assert b"owner-only" in first.bytes and len(second.spans) == 1
    assert b"owner-only" not in second.bytes and QUESTION.encode() not in second.bytes


async def _delegate(db, tmp_path, monkeypatch, failing: str | None):
    """A whole run whose root hands one task to a child. ``failing`` names the model that breaks."""
    enable_child_instructions(monkeypatch, True)
    harness = await ekit.setup(db, tmp_path, monkeypatch, [], with_child=True, admit_chat=True)
    seeded = harness.seeded
    harness.factory.scripts = {
        seeded.root_model: [kit.task_call(seeded.child_name, "t1"), AIMessage("owner-only answer")],
        seeded.child_model: [AIMessage("owner-only child answer")],
    }
    broken = {"root": seeded.root_model, "child": seeded.child_model}.get(failing or "")
    original = ekit.RecordingModel._agenerate

    async def answer(self, messages, stop=None, run_manager=None, **kwargs):
        if self._tag == broken:
            request = httpx2.Request("POST", "https://api.example.test")
            raise openai.InternalServerError(
                QUESTION, response=httpx2.Response(500, request=request), body=None
            )
        return await original(self, messages, stop, run_manager, **kwargs)

    monkeypatch.setattr(ekit.RecordingModel, "_agenerate", answer)
    payload = {"messages": [{"role": "user", "content": QUESTION}]}
    cfg = await ekit.entry_cfg(harness)
    return await ekit.run_through_worker(
        harness, seeded.run_id, cfg, payload, execute_agent_stream_langgraph
    )


async def test_calls_of_a_child_sit_under_the_child(
    both, concurrent_sqlite_sessions, db, tmp_path, monkeypatch
) -> None:
    first, second = both
    row = await _delegate(db, tmp_path, monkeypatch, None)
    assert row.status == "completed"
    [child] = first.named("agent.child")
    [root] = first.named("agent.chat")
    calls = [s for s in first.spans if s["type"] == "generation"]
    assert child.parent_id == root.span_id
    assert [s.parent_id for s in calls] == [root.span_id, child.span_id, root.span_id]
    [renamed] = [s for s in second.spans if s.span_id == child.span_id]
    assert renamed.name == "invoke_agent"
    assert renamed.values["gen_ai.agent.id"] == child["metadata.child_id"]
    assert b"owner-only" not in first.bytes and b"owner-only" not in second.bytes


@pytest.mark.parametrize("failing", ["root", "child"])
async def test_a_failure_shows_on_the_span_that_failed(
    both, concurrent_sqlite_sessions, db, tmp_path, monkeypatch, failing
) -> None:
    first, _ = both
    row = await _delegate(db, tmp_path, monkeypatch, failing)
    [root] = first.named("agent.chat")
    if failing == "root":
        assert row.status == "failed"
        assert (root["level"], root["status_message"]) == ("ERROR", row.error_code)
    else:
        [child] = first.named("agent.child")
        assert (child["level"], child["status_message"]) == ("ERROR", "child_failed")
        assert root["level"] == (None if row.status == "completed" else "ERROR")
    assert b"owner-only" not in first.bytes


@pytest.mark.parametrize(
    ("values", "said"),
    [
        ({"trace_otlp_endpoint": "https://example.test/v1/traces"}, []),
        ({"trace_otlp_endpoint": "example.test/v1/traces"}, ["not a full address"]),
        ({"trace_otlp_endpoint": "https://example.test/otel"}, ["/v1/traces"]),
        (
            {
                "trace_otlp_endpoint": "https://eu.api.smith.langchain.com/otel/v1/traces",
                "langsmith_tracing": True,
            },
            ["recorded twice"],
        ),
        (
            {
                "trace_otlp_endpoint": "https://langfuse.test/api/public/otel/v1/traces",
                "langfuse_public_key": "pk",
                "langfuse_secret_key": "sk",
                "langfuse_base_url": "https://langfuse.test",
            },
            ["twice"],
        ),
        (
            {
                "trace_otlp_endpoint": "https://example.test/v1/traces",
                "trace_otlp_headers": "a=b,x-api-key: hidden=value",
            },
            ["#2"],
        ),
    ],
)
def test_a_wrong_destination_is_reported_at_start(monkeypatch, caplog, values, said) -> None:
    for name in ("langfuse_public_key", "langfuse_secret_key", "langfuse_base_url"):
        monkeypatch.setattr(settings, name, "")
    monkeypatch.setattr(settings, "langsmith_tracing", False)
    for name, value in values.items():
        monkeypatch.setattr(settings, name, value)
    with caplog.at_level(logging.WARNING):
        otlp.check_destinations()
    assert len(caplog.messages) == len(said)
    assert all(part in message for part, message in zip(said, caplog.messages, strict=True))
    assert "hidden" not in caplog.text
    assert otlp.enabled() is (said != ["not a full address"])
