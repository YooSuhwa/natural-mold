from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent_runtime.message_utils import langchain_messages_to_response
from app.guardrails.history import model_copy, viewer_copy
from app.guardrails.middleware import Guard, GuardrailMiddleware
from app.guardrails.rules import BUILTIN_TEMPLATES
from app.guardrails.stream import StreamRedactor
from app.services.chat.secrets import _redact_response_tool_calls


def assistant(name="read_issue"):
    return AIMessage("", tool_calls=[{"name": name, "id": "call", "args": {}}])


def tool(name="read_issue", content="ok"):
    return ToolMessage(content=content, name=name, tool_call_id="call")


def test_only_visible_calls_supply_a_tool_name():
    result = langchain_messages_to_response([assistant(), tool()], uuid4())[-1]
    assert result.tool_name == "read_issue"
    for messages in (
        [tool()],
        [assistant(), HumanMessage("새 질문"), tool()],
        [assistant(), tool(), tool()],
    ):
        assert langchain_messages_to_response([*messages], uuid4())[-1].tool_name is None
    other = langchain_messages_to_response([assistant(), tool("hidden_alias")], uuid4())[-1]
    assert "hidden_alias" not in other.model_dump_json()


def test_public_name_is_removed_if_the_call_is_redacted():
    rows = langchain_messages_to_response([assistant(), tool()], uuid4())
    _redact_response_tool_calls(rows, secret_values=["read_issue"])
    assert "read_issue" not in rows[-1].model_dump_json()


@pytest.mark.parametrize("name", ["read_issue", "mcp_catalog_lookup", "research_search"])
async def test_signed_tool_source_is_not_replayed_or_streamed(name):
    value = "https://docs.example.org/file?X-Amz-Signature=temporary-value"
    result = tool(name, value)
    guard = Guard(BUILTIN_TEMPLATES["kr-default"], None)

    async def handler(_):
        return result

    checked = await GuardrailMiddleware(guard).awrap_tool_call(
        SimpleNamespace(tool_call={"name": name, "id": "call", "args": {}}), handler
    )
    restored = langchain_messages_to_response([assistant(name), result], uuid4())[-1]
    for msg in (
        checked,
        await StreamRedactor(guard).message(result),
        model_copy([result])[0],
        viewer_copy([result])[0],
        restored,
    ):
        assert "temporary-value" not in msg.content
        assert getattr(msg, "tool_call_id", None) == "call"
    assert value == result.content


@pytest.mark.parametrize("project", [model_copy, viewer_copy])
def test_file_history_preserves_plain_text_but_not_signed_artifacts_or_blocked_results(project):
    from app.guardrails.history import BLOCKED_RESULT

    value = "https://docs.example.org/file?X-Amz-Signature=temporary-value"
    raw = tool("read_file", value)
    attachment = ToolMessage(
        "description", name="read_file", tool_call_id="file", artifact={"url": value}
    )
    blocked = ToolMessage(
        "filtered", tool_call_id=raw.tool_call_id, response_metadata={BLOCKED_RESULT: True}
    )
    assert project([raw])[0] is raw
    for original, records in ((raw, [blocked]), (attachment, [])):
        restored = project([original], branch_records=records)[0]
        assert isinstance(restored, ToolMessage)
        assert restored.tool_call_id == original.tool_call_id
        assert "temporary-value" not in str(restored)
    assert raw.content == value and attachment.artifact == {"url": value}


async def test_signed_links_in_tool_events_and_across_chunks():
    from app.guardrails.stream import GuardrailStreamTransformer

    transform = GuardrailStreamTransformer(guard=Guard(BUILTIN_TEMPLATES["kr-default"], None))
    url = "https://files.example.org/a?x-amz-signature=private-value"
    for part in (url[:35], url[35:]):
        data = {"event": "tool-output-delta", "tool_call_id": "call", "delta": part}
        await transform.aprocess({"method": "tools", "params": {"data": data}})
        assert "private-value" not in str(data)
    done = {
        "event": "tool-finished",
        "tool_call_id": "call",
        "content": url,
        "artifact": {"link": url},
        "output": [url],
    }
    await transform.aprocess({"method": "tools", "params": {"data": done}})
    assert "private-value" not in str(done)
    assert done["tool_call_id"] == "call"


def test_duplicate_ids_are_ambiguous():
    message = assistant()
    message.tool_calls.append({"name": "other", "id": "call", "args": {}})
    assert langchain_messages_to_response([message, tool()], uuid4())[-1].tool_name is None


@pytest.mark.parametrize(
    "method", ["tools", "messages", "values", "protocol_replay", "share_traces"]
)
@pytest.mark.parametrize("signature", ["sig=", "X-Amz-Signature%3D", "X-Goog-Signature="])
def test_signed_links_are_not_exposed_by_old_trace_projection(method, signature):
    from app.agent_runtime.protocol_egress import project_and_redact_protocol_data

    url = f"https://files.example.org/a?{signature}unpublished"
    data = {"name": "lookup", "tool_call_id": "call", "type": "tool", "content": url}
    source = (
        [{"method": "tools", "data": data}]
        if "traces" in method or method == "protocol_replay"
        else data
    )
    cleaned = project_and_redact_protocol_data(method, source)
    assert "unpublished" not in str(cleaned)
    assert "lookup" in str(cleaned) and "call" in str(cleaned)
    assert "unpublished" in str(source)


@pytest.mark.parametrize("name", ["lookup_record", "mcp_catalog_lookup", "research_search"])
async def test_public_checkpoint_and_recovery_keep_each_authorized_source(db, name):
    from langchain_core.messages import messages_from_dict, messages_to_dict

    from app.services.chat_service import list_messages_from_checkpointer
    from scripts.evaluate_tool_sources import sample
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID
    from tests.test_attachment_message_id_backfill import _seed_conversation, _tree

    history = []
    expected = []
    for i in range(70):
        body, code, _ = await sample(name, i)
        payload = body["messages"][-1]["content"]
        identifier = f"call_{i}"
        history.extend(
            [
                HumanMessage("확인 번호", id=str(uuid4())),
                AIMessage(
                    "", id=str(uuid4()), tool_calls=[{"name": name, "id": identifier, "args": {}}]
                ),
                ToolMessage(payload, id=str(uuid4()), tool_call_id=identifier, name=name),
            ]
        )
        expected.append((identifier, name, code))
    restored = messages_from_dict(messages_to_dict(history))
    conv = await _seed_conversation(db)
    viewer = await list_messages_from_checkpointer(
        db,
        conv,
        user_id=None,
        tree=_tree(restored),
        context=unit_context(TEST_USER_ID),
        audience="viewer",
    )
    rows = [r for r in viewer if r.role == "tool"]
    for row, (identifier, source, code) in zip(rows, expected, strict=True):
        assert (row.tool_call_id, row.tool_name) == (identifier, source)
        assert code in row.content
    recovered = model_copy(restored)
    assert [
        (r.tool_call_id, r.name, r.content) for r in recovered if isinstance(r, ToolMessage)
    ] == [(r.tool_call_id, r.tool_name, r.content) for r in rows]


async def test_live_evaluation_calls_the_address_from_the_environment(monkeypatch, tmp_path):
    from scripts.evaluate_tool_sources import main

    addresses = []

    def gateway(request):
        addresses.append(str(request.url))
        reply = {
            "model": "test",
            "usage": {"total_tokens": 1},
            "choices": [{"message": {"content": "34102"}}],
        }
        return httpx.Response(200, json=reply, headers={"x-litellm-response-cost": "0.001"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(gateway))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_: client)
    monkeypatch.setenv("LITELLM_BASE_URL", "https://gateway.example/v1")
    monkeypatch.setenv("LITELLM_API_KEY", "test-key")

    await main(tmp_path / "result.jsonl", live=True, limit=1, start_case=0)

    assert set(addresses) == {"https://gateway.example/v1/chat/completions"}


@pytest.mark.parametrize("missing", ["LITELLM_BASE_URL", "LITELLM_API_KEY"])
async def test_live_evaluation_needs_the_address_and_the_key(monkeypatch, tmp_path, missing):
    from scripts.evaluate_tool_sources import main

    monkeypatch.setenv("LITELLM_BASE_URL", "https://gateway.example/v1")
    monkeypatch.setenv("LITELLM_API_KEY", "test-key")
    monkeypatch.delenv(missing)

    with pytest.raises(SystemExit, match="함께 지정하세요"):
        await main(tmp_path / "result.jsonl", live=True, limit=1, start_case=0)

    assert not (tmp_path / "result.jsonl").exists()
