from types import SimpleNamespace
from uuid import uuid4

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
