"""LangSmith gets no conversation text unless the operator asks for it."""

from __future__ import annotations

import gzip
import json
import re
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import langsmith
import pytest
import zstandard
from deepagents import SubAgent, create_deep_agent
from langchain_core.language_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import ToolException, tool
from langchain_core.tracers.langchain import wait_for_all_tracers

from app.agent_runtime.langgraph_agent_stream_runner import execute_agent_stream_langgraph
from app.config import settings
from app.conversation_gate.policy import GatePolicy
from app.observability import langfuse
from app.observability import langsmith as ours
from app.observability.conversation_privacy import conversation_trace_scope
from app.observability.langsmith import _names_only, configure_langsmith
from tests.authz import prepared_entry_testkit as ekit
from tests.authz import prepared_trigger_testkit as tkit
from tests.llm_gateway.fakes import ANSWERS, Provider, frame, model
from tests.observability.test_run_spans import RUN, config

PROMPT, ANSWER = "SECRET-PROMPT-7731", "SECRET-ANSWER-7731"


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[bytes]]:
    got: list[bytes] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: Any) -> None:
            return None

        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def do_POST(self) -> None:
            if size := self.headers.get("content-length"):
                body = self.rfile.read(int(size))
            else:
                body = b""
                while count := int(self.rfile.readline().strip() or b"0", 16):
                    body += self.rfile.read(count)
                    self.rfile.readline()
            match self.headers.get("content-encoding"):
                case "gzip":
                    body = gzip.decompress(body)
                case "zstd":
                    body = zstandard.ZstdDecompressor().decompressobj().decompress(body)
            got.append(body)
            self.send_response(202)
            self.end_headers()
            self.wfile.write(b"{}")

        do_PATCH = do_POST

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(settings, "langsmith_tracing", True)
    monkeypatch.setattr(settings, "langsmith_endpoint", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(settings, "langsmith_api_key", "fake")
    yield got
    monkeypatch.undo()
    configure_langsmith()
    langsmith.configure(client=None, enabled=None, project_name=None)
    server.shutdown()


def _without_descriptions(sent: list[bytes]) -> bytes:
    """A scripted model's own description quotes its answers; a real model's does not."""
    return re.sub(
        rb'name="post\.[^"]+\.serialized".*?(?=\r\n--)', b"", b"".join(sent), flags=re.DOTALL
    )


@pytest.mark.parametrize("capture", [False, True])
async def test_a_conversation_never_leaves(
    db: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, sent: list[bytes], capture: bool
) -> None:
    monkeypatch.setattr(settings, "langsmith_capture_input_output", capture)
    assert configure_langsmith()
    harness = await ekit.setup(db, tmp_path, monkeypatch, [AIMessage(ANSWER)], with_child=False)
    row = await ekit.run_through_worker(
        harness,
        harness.seeded.run_id,
        await ekit.entry_cfg(harness),
        {"messages": [{"role": "user", "content": PROMPT}]},
        execute_agent_stream_langgraph,
    )
    wait_for_all_tracers()
    body = _without_descriptions(sent)
    assert row.status == "completed" and sent
    assert PROMPT.encode() not in body and ANSWER.encode() not in body
    assert b"langgraph_node" in body


@pytest.mark.parametrize(
    ("source", "capture", "mode", "leaves"),
    [
        ("trigger", True, "single_tenant", True),
        ("trigger", False, "single_tenant", False),
        ("trigger", True, "multi_tenant", False),
        ("chat", True, "single_tenant", False),
    ],
)
async def test_other_runs_send_text_only_when_asked_for(
    monkeypatch: pytest.MonkeyPatch,
    sent: list[bytes],
    source: str,
    capture: bool,
    mode: str,
    leaves: bool,
) -> None:
    monkeypatch.setattr(settings, "langsmith_capture_input_output", capture)
    monkeypatch.setattr(settings, "deployment_mode", mode)
    configure_langsmith()
    context = langfuse.build_langfuse_run_context(config(), run_id=RUN, source=source)
    with context.activate():
        await GenericFakeChatModel(messages=iter([AIMessage(ANSWER)])).ainvoke(PROMPT)
    wait_for_all_tracers()
    if ours._bodies:
        ours._bodies.flush()
    body = _without_descriptions(sent)
    assert sent and (PROMPT.encode() in body, ANSWER.encode() in body) == (leaves, leaves)


@pytest.mark.parametrize("source", ["chat", "trigger"])
async def test_every_run_is_recorded_in_the_configured_project(
    monkeypatch: pytest.MonkeyPatch, sent: list[bytes], source: str
) -> None:
    monkeypatch.setattr(settings, "langsmith_project", "our-project")
    monkeypatch.setattr(settings, "langsmith_capture_input_output", True)
    configure_langsmith()
    context = langfuse.build_langfuse_run_context(config(), run_id=RUN, source=source)
    with context.activate():
        await GenericFakeChatModel(messages=iter([AIMessage(ANSWER)])).ainvoke(PROMPT)
    wait_for_all_tracers()
    if ours._bodies:
        ours._bodies.flush()
    assert set(re.findall(rb'"session_name":"([^"]*)"', b"".join(sent))) == {b"our-project"}


@pytest.mark.parametrize(("template", "leaves"), [("kr-minimum", False), ("", True)])
async def test_a_schedule_sends_its_text_only_when_no_rules_protect_it(
    db: Any,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[bytes],
    template: str,
    leaves: bool,
) -> None:
    monkeypatch.setattr(settings, "langsmith_capture_input_output", True)
    monkeypatch.setattr(settings, "guardrail_default_template", template)
    configure_langsmith()
    seeded = await tkit.seed_trigger(db)
    tkit.install(monkeypatch, tmp_path, seeded, {seeded.root_model: [AIMessage(ANSWER)]})
    await tkit.execute(seeded)
    [run] = await tkit.trigger_runs(seeded)
    wait_for_all_tracers()
    if ours._bodies:
        ours._bodies.flush()
    assert run.status == "success" and sent
    assert (ANSWER.encode() in _without_descriptions(sent)) is leaves


def test_errors_keep_only_their_type() -> None:
    error = "BadRequestError(\"400 'SECRET-PROMPT-7731' is too long\")\nTraceback ..."
    assert _names_only({"error": error, "api_key": "abc"}) == {
        "error": "BadRequestError [숨김]",
        "api_key": "[숨김]",
    }


async def test_only_our_switch_turns_it_on(
    monkeypatch: pytest.MonkeyPatch, sent: list[bytes]
) -> None:
    monkeypatch.setattr(settings, "langsmith_tracing", False)
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    assert configure_langsmith() is False
    await GenericFakeChatModel(messages=iter([AIMessage(ANSWER)])).ainvoke(PROMPT)
    wait_for_all_tracers()
    assert not sent


def test_the_run_worker_reads_the_same_file(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import _settings_from_env_file
    from app.jobs import worker

    for name in ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING_V2"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text("LANGSMITH_TRACING=true\n")
    assert _settings_from_env_file(tmp_path / ".env").langsmith_tracing is True
    called = []
    monkeypatch.setattr(ours, "configure_langsmith", lambda: called.append(1))
    with pytest.raises(SystemExit):
        worker.main(["--help"])
    assert called == [1]


@tool
def lookup_stock(place: str) -> str:
    """SECRET-TOOL-DESCRIPTION"""
    if place == "SECRET-CLOSED":
        raise ToolException("SECRET-TOOL-ERROR")
    return "SECRET-TOOL-RESULT"


lookup_stock.handle_tool_error = True


def _turn(*content: dict[str, Any], read: int = 0) -> str:
    calls = any(item["type"] == "tool_use" for item in content)
    return json.dumps(
        {
            "id": "m",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-4-6",
            "content": content,
            "stop_reason": "tool_use" if calls else "end_turn",
            "stop_sequence": None,
            "usage": {
                "input_tokens": 60,
                "output_tokens": 20,
                "cache_read_input_tokens": read,
                "cache_creation_input_tokens": 0,
            },
        }
    )


def _use(name: str, **values: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": f"toolu_{name}", "name": name, "input": values}


async def _delegate(monkeypatch: pytest.MonkeyPatch, source: str, last: Any) -> None:
    """A root that hands work to a child whose tool fails, with ``last`` as the root's answer."""
    monkeypatch.setitem(ANSWERS, "anthropic", json.loads)
    Provider(
        503,
        _turn(_use("task", description="SECRET-TASK", subagent_type="researcher")),
        _turn(_use("lookup_stock", place="SECRET-CLOSED"), read=900),
        _turn({"type": "text", "text": "SECRET-CHILD-ANSWER"}),
        last,
    ).install(monkeypatch)
    context = langfuse.build_langfuse_run_context(config(), run_id=RUN, source=source)
    chat = model("anthropic")
    child: SubAgent = {
        "name": "researcher",
        "description": "SECRET-CHILD-DESCRIPTION",
        "system_prompt": "SECRET-CHILD-PROMPT",
        "tools": [lookup_stock],
        "model": chat,
    }
    agent = create_deep_agent(
        chat, tools=[lookup_stock], system_prompt="SECRET-SYSTEM-PROMPT", subagents=[child]
    )
    options = {"configurable": {"thread_id": "conv-1", "note": "SECRET-SETTING"}}
    with context.activate():
        await agent.ainvoke(
            {"messages": [HumanMessage("SECRET-QUESTION")]}, context.configure_config(options)
        )
    wait_for_all_tracers()


@pytest.mark.parametrize("source", ["chat", "trigger"])
@pytest.mark.parametrize("fails", [False, True])
async def test_no_field_of_a_run_quotes_a_person(
    monkeypatch: pytest.MonkeyPatch, sent: list[bytes], source: str, fails: bool
) -> None:
    configure_langsmith()
    answer = _turn({"type": "text", "text": "SECRET-ANSWER"})
    if fails:
        with pytest.raises(Exception, match="SECRET-REFUSED"):
            await _delegate(monkeypatch, source, (400, {"message": "SECRET-REFUSED"}))
        wait_for_all_tracers()
    else:
        await _delegate(monkeypatch, source, answer)
    body = b"".join(sent)
    assert not re.findall(rb"SECRET-[A-Z-]+", body)
    for kept in (b"researcher", b"lookup_stock", b"claude-sonnet-4-6", b'"thread_id":"conv-1"'):
        assert kept in body
    assert re.search(rb'"input_token_details":{[^}]*"cache_read":900', body)
    assert (b"BadRequest" in body or b"InvalidRequest" in body) is fails


async def test_the_pieces_of_a_streamed_answer_stay(
    monkeypatch: pytest.MonkeyPatch, sent: list[bytes]
) -> None:
    configure_langsmith()
    Provider([frame("SECRET-"), frame("ANSWER"), "[DONE]"]).install(monkeypatch)
    with langfuse.build_langfuse_run_context(config(), run_id=RUN, source="chat").activate():
        assert [piece.text async for piece in model("openai").astream("SECRET-QUESTION")]
    wait_for_all_tracers()
    assert b"new_token" in b"".join(sent) and b"SECRET-" not in b"".join(sent)


@pytest.mark.parametrize("name", ["LANGSMITH_OTEL_ENABLED", "LANGSMITH_OTEL_ONLY", "MODE"])
def test_the_environment_cannot_move_runs_to_opentelemetry(
    monkeypatch: pytest.MonkeyPatch, sent: list[bytes], name: str
) -> None:
    from langsmith.utils import get_env_var

    monkeypatch.setenv(*(("LANGSMITH_TRACING_MODE", "otel") if name == "MODE" else (name, "true")))
    get_env_var.cache_clear()
    try:
        monkeypatch.setattr(settings, "langsmith_capture_input_output", True)
        configure_langsmith()
        assert ours._bodies is not None and ours._bodies.tracing_mode == "langsmith"
        assert langsmith.get_current_run_tree() is None
        assert langsmith.run_trees.get_cached_client().tracing_mode == "langsmith"
    finally:
        get_env_var.cache_clear()


async def test_a_protected_conversation_is_not_recorded_at_all(
    monkeypatch: pytest.MonkeyPatch, sent: list[bytes]
) -> None:
    configure_langsmith()
    cfg = config()
    cfg.conversation_gate = GatePolicy(cfg.org_context.tenant_id, "enforce")
    context = langfuse.build_langfuse_run_context(cfg, run_id=RUN, source="chat")
    with conversation_trace_scope(cfg, source="chat"), context.activate():
        await GenericFakeChatModel(messages=iter([AIMessage(ANSWER)])).ainvoke(PROMPT)
    wait_for_all_tracers()
    assert not sent
