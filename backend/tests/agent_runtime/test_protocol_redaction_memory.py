"""memory 계열 custom 이벤트의 영속 redaction 계약 (W2-3 회상 이벤트 포함).

영속/공유 표면(redact_memory=True 기본값)에는 기억 내용이 남지 않아야 하고,
소유자 라이브 wire(redact_memory=False)는 내용을 그대로 전달한다.
"""

from __future__ import annotations

import pytest

from app.agent_runtime import event_names
from app.agent_runtime.protocol_redaction import REDACTED_MEMORY_FIELD, redact_protocol_data


def _recalled_event() -> dict:
    return {
        "name": "moldy.memory_recalled",
        "payload": {
            "memories": [
                {"id": "m1", "scope": "user", "content": "한국어 선호"},
                {"id": "m2", "scope": "agent", "content": "표로 정리"},
            ]
        },
    }


def test_persistence_redacts_memory_recalled_content() -> None:
    redacted = redact_protocol_data("custom", _recalled_event())

    briefs = redacted["payload"]["memories"]
    assert [brief["content"] for brief in briefs] == [
        REDACTED_MEMORY_FIELD,
        REDACTED_MEMORY_FIELD,
    ]
    # id/scope는 유지 — 프론트가 리로드 시 메모리 API 재조회로 내용을 복원한다.
    assert [brief["id"] for brief in briefs] == ["m1", "m2"]
    assert [brief["scope"] for brief in briefs] == ["user", "agent"]


def test_live_wire_keeps_memory_recalled_content() -> None:
    passed = redact_protocol_data("custom", _recalled_event(), redact_memory=False)
    assert passed["payload"]["memories"][0]["content"] == "한국어 선호"


def test_memory_proposed_custom_event_still_redacted() -> None:
    event = {
        "name": "memory_proposed",
        "payload": {"id": "p1", "scope": "user", "content": "비밀 취향", "reason": "이유"},
    }
    redacted = redact_protocol_data("custom", event)
    assert redacted["payload"]["content"] == REDACTED_MEMORY_FIELD
    assert redacted["payload"]["reason"] == REDACTED_MEMORY_FIELD


def test_non_memory_custom_event_untouched() -> None:
    event = {"name": "moldy.subagent_names", "payload": {"names": {"agent_1": "리서처"}}}
    assert redact_protocol_data("custom", event) == event


@pytest.mark.parametrize(
    "name",
    [
        value
        for key, value in vars(event_names).items()
        if key.startswith(("MEMORY_", "AGENT_MEMO_"))
    ],
)
def test_every_declared_memory_event_hides_its_text_in_persistence(name: str) -> None:
    payload = {"id": "example", "content": "sample text", "reason": "sample reason"}
    event = {"name": name, "payload": payload}
    assert redact_protocol_data("custom", event)["payload"] == {
        "id": "example",
        "content": REDACTED_MEMORY_FIELD,
        "reason": REDACTED_MEMORY_FIELD,
    }
    assert redact_protocol_data("custom", event, redact_memory=False)["payload"] == payload


def test_runtime_memory_tools_are_classified_for_redaction() -> None:
    from app.agent_runtime.memory_event_projection import MEMORY_TOOL_NAMES
    from app.agent_runtime.protocol_redaction import MEMORY_RESULT_TOOL_NAMES
    from app.agent_runtime.tools.memory import build_memory_search_tool, build_memory_tools
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID

    context = unit_context(TEST_USER_ID)
    writers = build_memory_tools(
        context=context,
        agent_id=str(TEST_USER_ID),
        conversation_id=None,
        is_trigger_mode=False,
        agent_memo_proposals=True,
    )
    reader = build_memory_search_tool(context=context, agent_id=None, scopes="both", run_id=None)
    assert {tool.name for tool in writers} == MEMORY_TOOL_NAMES
    assert reader.name in MEMORY_RESULT_TOOL_NAMES
