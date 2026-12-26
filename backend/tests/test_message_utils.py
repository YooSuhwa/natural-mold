from __future__ import annotations

import uuid
from typing import cast

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.messages.ai import UsageMetadata

from app.agent_runtime.message_utils import (
    RuntimeMessage,
    content_to_text,
    convert_to_langchain_messages,
    extract_json_from_markdown,
    langchain_messages_to_response,
    strip_json_blocks,
)
from app.agent_runtime.offload_storage_types import OffloadKind, logical_offload_id


class TestConvertToLangchainMessages:
    def test_system_message(self):
        msgs = convert_to_langchain_messages([{"role": "system", "content": "You are helpful."}])
        assert len(msgs) == 1
        assert isinstance(msgs[0], SystemMessage)
        assert msgs[0].content == "You are helpful."

    def test_user_message(self):
        msgs = convert_to_langchain_messages([{"role": "user", "content": "Hello"}])
        assert len(msgs) == 1
        assert isinstance(msgs[0], HumanMessage)
        assert msgs[0].content == "Hello"

    def test_assistant_message(self):
        msgs = convert_to_langchain_messages([{"role": "assistant", "content": "Hi there"}])
        assert len(msgs) == 1
        assert isinstance(msgs[0], AIMessage)
        assert msgs[0].content == "Hi there"

    def test_mixed_roles(self):
        msgs = convert_to_langchain_messages(
            [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "usr"},
                {"role": "assistant", "content": "asst"},
            ]
        )
        assert len(msgs) == 3
        assert isinstance(msgs[0], SystemMessage)
        assert isinstance(msgs[1], HumanMessage)
        assert isinstance(msgs[2], AIMessage)

    def test_unknown_role_skipped(self):
        msgs = convert_to_langchain_messages(
            [
                {"role": "unknown", "content": "???"},
                {"role": "user", "content": "Hello"},
            ]
        )
        assert len(msgs) == 1
        assert isinstance(msgs[0], HumanMessage)

    def test_empty_list(self):
        msgs = convert_to_langchain_messages([])
        assert msgs == []


class TestExtractJsonFromMarkdown:
    def test_single_json_block(self):
        content = 'Here is data:\n```json\n{"name": "Agent", "model": "gpt-4o"}\n```'
        result = extract_json_from_markdown(content)
        assert result == {"name": "Agent", "model": "gpt-4o"}

    def test_multiple_json_blocks_merged(self):
        content = '```json\n{"name": "Agent"}\n```\nSome text\n```json\n{"model": "gpt-4o"}\n```'
        result = extract_json_from_markdown(content)
        assert result == {"name": "Agent", "model": "gpt-4o"}

    def test_invalid_json_skipped(self):
        content = '```json\n{invalid json}\n```\n```json\n{"valid": true}\n```'
        result = extract_json_from_markdown(content)
        assert result == {"valid": True}

    def test_all_invalid_json_returns_none(self):
        content = "```json\n{broken\n```"
        result = extract_json_from_markdown(content)
        assert result is None

    def test_no_json_blocks_returns_none(self):
        content = "Just some plain text without any code blocks."
        result = extract_json_from_markdown(content)
        assert result is None

    def test_empty_string(self):
        result = extract_json_from_markdown("")
        assert result is None


class TestLangchainMessagesToResponse:
    """Anthropic이 list-of-blocks content를 반환할 때 응답 변환이 text만 추출하는지 검증.

    회귀 방지: 이전 구현은 `str(list)`로 직렬화해 사용자에게 raw dict repr이 노출됐다.
    """

    def test_string_content_passthrough(self):
        conv_id = uuid.uuid4()
        result = langchain_messages_to_response([AIMessage(content="안녕하세요")], conv_id)
        assert len(result) == 1
        assert result[0].role == "assistant"
        assert result[0].content == "안녕하세요"

    def test_anthropic_list_content_text_blocks_only(self):
        """text 블록만 concat. tool_use 블록은 무시 (tool_calls로 별도 노출)."""
        conv_id = uuid.uuid4()
        msg = AIMessage(
            content=[
                {"type": "text", "text": "직원 정보를 검색해볼게요!", "index": 0},
                {
                    "type": "tool_use",
                    "id": "toolu_01ABC",
                    "name": "search_employees",
                    "input": {"query": "김하람"},
                    "index": 1,
                },
            ]
        )
        result = langchain_messages_to_response([msg], conv_id)
        assert result[0].content == "직원 정보를 검색해볼게요!"

    def test_anthropic_multi_text_blocks_concatenated(self):
        conv_id = uuid.uuid4()
        msg = AIMessage(
            content=[
                {"type": "text", "text": "김하람 님의 팀 정보:\n"},
                {"type": "text", "text": "- 소속: 예시지원팀"},
            ]
        )
        result = langchain_messages_to_response([msg], conv_id)
        assert result[0].content == "김하람 님의 팀 정보:\n- 소속: 예시지원팀"

    def test_private_reasoning_blocks_are_not_displayed(self):
        private = "PRIVATE_CHAIN_OF_THOUGHT_DO_NOT_LEAK"
        content = [
            {"type": "reasoning", "text": private, "summary": private},
            {"type": "thinking", "thinking": private},
            {"type": "reasoning_content", "reasoning": private},
            {"type": "text", "text": "사용자에게 보여줄 답변"},
        ]

        assert content_to_text(content) == "사용자에게 보여줄 답변"
        assert private not in content_to_text(content)
        assert content_to_text({"type": "reasoning", "text": private}) == ""

    def test_empty_list_content(self):
        conv_id = uuid.uuid4()
        msg = AIMessage(content=[])
        result = langchain_messages_to_response([msg], conv_id)
        assert result[0].content == ""

    def test_list_content_with_only_tool_use(self):
        """tool_use만 있는 응답(보조 텍스트 없음)은 빈 문자열."""
        conv_id = uuid.uuid4()
        msg = AIMessage(
            content=[
                {
                    "type": "tool_use",
                    "id": "toolu_01XYZ",
                    "name": "search_employees",
                    "input": {},
                }
            ]
        )
        result = langchain_messages_to_response([msg], conv_id)
        assert result[0].content == ""

    def test_text_block_without_text_field_skipped(self):
        """text 키가 없거나 비-string이면 스킵."""
        conv_id = uuid.uuid4()
        msg = AIMessage(
            content=[
                {"type": "text"},
                {"type": "text", "text": None},
                {"type": "text", "text": "정상"},
            ]
        )
        result = langchain_messages_to_response([msg], conv_id)
        assert result[0].content == "정상"

    def test_tool_message_string_content(self):
        conv_id = uuid.uuid4()
        msg = ToolMessage(content="결과", tool_call_id="toolu_1")
        result = langchain_messages_to_response([msg], conv_id)
        assert result[0].role == "tool"
        assert result[0].content == "결과"
        assert result[0].tool_call_id == "toolu_1"

    def test_tool_message_projects_exact_large_result_pointer_without_mutating_source(self):
        conv_id = uuid.uuid4()
        tool_call_id = "call_a_b_c"
        path = "/large_tool_results/call_a_b_c"
        content = (
            f"Tool result too large, the result of this tool call {tool_call_id} was saved in the "
            f"filesystem at this path: {path}\n\n"
        )
        msg = ToolMessage(content=content, tool_call_id=tool_call_id)

        [response] = langchain_messages_to_response([msg], conv_id)

        assert response.content == content.replace(
            path, logical_offload_id(OffloadKind.SPILL, path)
        )
        assert path not in response.content
        assert msg.content == content

    def test_human_summary_projects_history_path_and_unknown_marker_fails_closed(self):
        conv_id = uuid.uuid4()
        history_path = "/conversation_history/session_0123456789abcdef0123456789abcdef.md"
        raw_summary = f"Summary persisted at {history_path}"
        unknown_internal = "/private/.moldy-internal/offload/history/secret"
        summary = HumanMessage(content=raw_summary)
        unknown = HumanMessage(content=f"Do not expose {unknown_internal}")

        responses = langchain_messages_to_response([summary, unknown], conv_id)

        assert responses[0].content == raw_summary.replace(
            history_path, logical_offload_id(OffloadKind.HISTORY, history_path)
        )
        assert history_path not in responses[0].content
        assert responses[1].content == "internal_reference_redacted"
        assert summary.content == raw_summary
        assert unknown.content == f"Do not expose {unknown_internal}"

    def test_message_response_projects_tool_call_payload_without_mutating_source(self):
        conv_id = uuid.uuid4()
        path = "/large_tool_results/call_a_b_c"
        msg = AIMessage(
            content="tool request",
            tool_calls=[
                {
                    "name": "read_large_result",
                    "args": {"offload_path": path, "spill_id": "spoofed"},
                    "id": "call_a_b_c",
                    "type": "tool_call",
                }
            ],
        )

        [response] = langchain_messages_to_response([msg], conv_id)

        assert response.tool_calls == [
            {
                "name": "read_large_result",
                "args": {"spill_id": logical_offload_id(OffloadKind.SPILL, path)},
                "id": "call_a_b_c",
                "type": "tool_call",
            }
        ]
        assert msg.tool_calls[0]["args"]["offload_path"] == path


class TestUsageExtraction:
    """W7 — AIMessage.usage_metadata가 MessageResponse.usage로 평탄화된다."""

    def test_ai_message_with_usage_metadata(self):
        conv_id = uuid.uuid4()
        msg = AIMessage(content="hi")
        msg.usage_metadata = cast(
            UsageMetadata,
            {
                "input_tokens": 1200,
                "output_tokens": 80,
                "input_token_details": {"cache_creation": 800, "cache_read": 300},
            },
        )
        [resp] = langchain_messages_to_response([msg], conv_id)
        assert resp.usage is not None
        assert resp.usage.prompt_tokens == 1200
        assert resp.usage.completion_tokens == 80
        assert resp.usage.cache_creation_tokens == 800
        assert resp.usage.cache_read_tokens == 300

    def test_ai_message_without_cache_details(self):
        """``input_token_details`` 없으면 cache_*는 0으로 채워진다."""
        conv_id = uuid.uuid4()
        msg = AIMessage(content="hi")
        msg.usage_metadata = cast(UsageMetadata, {"input_tokens": 100, "output_tokens": 50})
        [resp] = langchain_messages_to_response([msg], conv_id)
        assert resp.usage is not None
        assert resp.usage.prompt_tokens == 100
        assert resp.usage.completion_tokens == 50
        assert resp.usage.cache_creation_tokens == 0
        assert resp.usage.cache_read_tokens == 0

    def test_user_message_has_no_usage(self):
        conv_id = uuid.uuid4()
        msg = HumanMessage(content="hi")
        [resp] = langchain_messages_to_response([msg], conv_id)
        assert resp.usage is None

    def test_ai_message_with_zero_tokens_has_no_usage(self):
        """모든 필드 0이면 ``None`` — 클라이언트가 hover 팝오버 자체를 렌더 안 함."""
        conv_id = uuid.uuid4()
        msg = AIMessage(content="")
        msg.usage_metadata = cast(UsageMetadata, {"input_tokens": 0, "output_tokens": 0})
        [resp] = langchain_messages_to_response([msg], conv_id)
        assert resp.usage is None

    def test_estimated_cost_calculated_from_model_pricing(self):
        """W7-4 — agent.model 단가가 주어지면 cost를 계산해 응답에 박는다."""
        conv_id = uuid.uuid4()
        msg = AIMessage(content="hi")
        msg.usage_metadata = cast(UsageMetadata, {"input_tokens": 1000, "output_tokens": 500})
        [resp] = langchain_messages_to_response(
            [msg],
            conv_id,
            cost_per_input_token=3e-6,
            cost_per_output_token=15e-6,
        )
        assert resp.usage is not None
        assert resp.usage.estimated_cost == pytest.approx(0.0105, rel=1e-9)

    def test_estimated_cost_none_when_no_pricing(self):
        """단가가 None이면 cost는 채우지 않음 (envelope 합산이 0)."""
        conv_id = uuid.uuid4()
        msg = AIMessage(content="hi")
        msg.usage_metadata = cast(UsageMetadata, {"input_tokens": 100, "output_tokens": 50})
        [resp] = langchain_messages_to_response([msg], conv_id)
        assert resp.usage is not None
        assert resp.usage.estimated_cost is None


class TestStripJsonBlocks:
    def test_removes_json_blocks(self):
        content = 'Before\n```json\n{"key": "value"}\n```\nAfter'
        result = strip_json_blocks(content)
        assert result == "Before\n\nAfter"

    def test_removes_multiple_blocks(self):
        content = 'Start\n```json\n{"a": 1}\n```\nMiddle\n```json\n{"b": 2}\n```\nEnd'
        result = strip_json_blocks(content)
        assert "json" not in result
        assert "Start" in result
        assert "Middle" in result
        assert "End" in result

    def test_no_blocks_returns_original(self):
        content = "No code blocks here."
        result = strip_json_blocks(content)
        assert result == "No code blocks here."


def test_rest_messages_retain_checkpoint_identity_for_runtime_actions() -> None:
    conversation_id = uuid.uuid4()
    responses = langchain_messages_to_response(
        [AIMessage(id="lc_run--fallback-answer", content="Pin this answer")],
        conversation_id,
    )
    assert responses[0].id == uuid.uuid5(uuid.NAMESPACE_URL, "lc_run--fallback-answer")
    assert responses[0].model_dump().get("runtime_message_id") == "lc_run--fallback-answer"


def test_rest_messages_without_checkpoint_ids_keep_a_stable_runtime_identity() -> None:
    conversation_id = uuid.uuid4()
    responses = langchain_messages_to_response(
        [AIMessage(content="Answer", id=None)], conversation_id
    )
    assert responses[0].id == uuid.uuid5(conversation_id, "0")
    assert responses[0].model_dump().get("runtime_message_id") == "synthetic-0"


def test_only_scheduled_inputs_keep_the_firing_message_id():
    messages: list[RuntimeMessage] = [
        {"role": "user", "content": "same body", "id": "a67ea295-0786-434a-8e27-23aef8023cd6"}
    ]
    assert convert_to_langchain_messages(messages)[0].id is None
    assert convert_to_langchain_messages(messages, schedule=True)[0].id == messages[0].get("id")
