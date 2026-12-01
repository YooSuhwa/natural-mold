"""Builder approval decisions at the AG-UI and graph input boundaries."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from ag_ui.core import ResumeEntry
from langgraph.types import Command

from app.agent_runtime.builder_v3.conversation_input import builder_graph_input
from app.agent_runtime.builder_v3.interrupts import (
    builder_review_payload,
    decisions_to_builder_response,
)
from app.agent_runtime.runtime_config import BuilderGraphConfig
from app.exceptions import ValidationError
from app.schemas.conversation_resume import Decision
from app.services.ag_ui_resume_decisions import checkpoint_response


class TestDecisionsToBuilderResponse:
    def test_approve_maps_to_approved_dict(self):
        out = decisions_to_builder_response([Decision(type="approve")])
        assert out == {"approved": True}

    def test_reject_with_message_carries_revision_message(self):
        out = decisions_to_builder_response([Decision(type="reject", message="이름 다시")])
        assert out == {"approved": False, "revision_message": "이름 다시"}

    def test_reject_without_message_uses_empty_string(self):
        out = decisions_to_builder_response([Decision(type="reject")])
        assert out == {"approved": False, "revision_message": ""}

    def test_respond_returns_message_string(self):
        out = decisions_to_builder_response([Decision(type="respond", message="옵션 A")])
        assert out == "옵션 A"

    def test_edit_falls_back_to_approve(self):
        # builder graph 는 edit args 를 사용하지 않음 — approve fallback
        out = decisions_to_builder_response(
            [
                Decision(
                    type="edit",
                    edited_action={"name": "x", "args": {"k": "v"}},
                )
            ]
        )
        assert out == {"approved": True}

    def test_empty_list_returns_none(self):
        assert decisions_to_builder_response([]) is None


@pytest.mark.parametrize(
    ("review", "decision", "expected"),
    [
        ({"type": "approval", "phase": 8}, {"type": "approve"}, {"approved": True}),
        (
            {"type": "image_choice", "phase": 6},
            {"type": "respond", "message": "옵션 A"},
            "옵션 A",
        ),
    ],
)
async def test_ag_ui_decision_translates_only_the_addressed_builder_slot(
    review: dict, decision: dict, expected: object
) -> None:
    entry = ResumeEntry(
        interrupt_id="builder-slot", status="resolved", payload={"decisions": [decision]}
    )
    answer = checkpoint_response(entry, value=builder_review_payload(review), native_kind="builder")
    config = MagicMock(spec=BuilderGraphConfig)
    config.initial_state = {
        "session_id": "session",
        "user_id": "u",
        "org_id": "o",
        "tenant_id": "t",
    }
    graph = SimpleNamespace(
        aget_state=AsyncMock(return_value=SimpleNamespace(values=config.initial_state))
    )
    translated = await builder_graph_input(
        config, graph, {}, Command(resume={entry.interrupt_id: answer})
    )
    assert isinstance(translated, Command)
    assert translated.resume == {entry.interrupt_id: expected}


@pytest.mark.parametrize("payload", [{"response": "legacy"}, {"decisions": []}])
def test_ag_ui_builder_rejects_answers_without_its_decision(payload: dict) -> None:
    entry = ResumeEntry(interrupt_id="builder-slot", status="resolved", payload=payload)
    review = builder_review_payload({"type": "approval", "phase": 8})
    with pytest.raises(ValidationError) as error:
        checkpoint_response(entry, value=review, native_kind="builder")
    assert error.value.status == 422


class TestPhase6JsonStringFallback:
    """The image steps accept a structured choice serialized in AG-UI text."""

    def test_parse_choice_response_json_object_string_promotes_to_dict(self):
        """``'{"choice":"skip","prompt":"p"}'`` → dict 분기."""
        from app.agent_runtime.builder_v3.nodes._helpers import (
            parse_choice_response,
        )

        choice, prompt = parse_choice_response('{"choice":"skip","prompt":"p"}')
        assert choice == "skip"
        assert prompt == "p"

    def test_parse_choice_response_json_with_auto_prompt_key(self):
        """image_choice 카드는 ``auto_prompt`` 키도 지원."""
        from app.agent_runtime.builder_v3.nodes._helpers import (
            parse_choice_response,
        )

        choice, prompt = parse_choice_response('{"choice":"generate","auto_prompt":"a"}')
        assert choice == "generate"
        assert prompt == "a"

    def test_parse_choice_response_invalid_json_falls_through_to_string(self):
        """JSON.parse 실패 시 평범한 string 옵션으로 취급 — 기존 동작 보존."""
        from app.agent_runtime.builder_v3.nodes._helpers import (
            parse_choice_response,
        )

        choice, prompt = parse_choice_response("{not-json}")
        # 잘못된 JSON 은 lower() 처리된 원본 string 그대로 반환
        assert choice == "{not-json}"
        assert prompt == ""

    def test_parse_choice_response_preserves_dict_and_plain_string(self):
        """dict 직접 입력 / plain string 옵션 — 기존 분기 보존 (회귀 가드)."""
        from app.agent_runtime.builder_v3.nodes._helpers import (
            parse_choice_response,
        )

        # dict 직접 입력
        c1, p1 = parse_choice_response({"choice": "SKIP", "prompt": "x"})
        assert c1 == "skip"
        assert p1 == "x"

        # plain string 옵션 라벨 — JSON 형태 아니므로 lower() 만 적용
        c2, p2 = parse_choice_response("skip")
        assert c2 == "skip"
        assert p2 == ""

    def test_parse_choice_response_prompt_keys_ordering(self):
        """image_approval 은 ``prompt_keys=("prompt",)`` 로 ``auto_prompt`` 무시."""
        from app.agent_runtime.builder_v3.nodes._helpers import (
            parse_choice_response,
        )

        choice, prompt = parse_choice_response(
            {"choice": "regenerate", "auto_prompt": "ignored"},
            prompt_keys=("prompt",),
        )
        assert choice == "regenerate"
        assert prompt == ""

    @pytest.mark.asyncio
    async def test_phase6_choice_wait_node_accepts_json_string(self, monkeypatch):
        """phase6_choice_wait 노드 자체가 JSON string 을 받아 skip 분기로 진입.

        ``langgraph.types.interrupt`` 호출을 mocking 해서 JSON string 응답을
        주입한 뒤 노드가 image_skipped=True + current_phase=7 로 전이하는지 검증.
        """
        from app.agent_runtime.builder_v3.nodes import phase6_image

        # interrupt 가 JSON 객체 string 을 반환하도록 monkeypatch
        def _fake_interrupt(_payload):
            return '{"choice":"skip","prompt":"unused"}'

        monkeypatch.setattr(phase6_image, "interrupt", _fake_interrupt)

        state = {
            "messages": [],
            "session_id": "s1",
            "intent": {
                "agent_name_ko": "테스트",
                "agent_description": "d",
                "primary_task_type": "x",
            },
            "todos": None,
            "pending_tool_call_id": "tc-skip-json",
        }

        result = await phase6_image.phase6_choice_wait(state)  # type: ignore[arg-type]
        assert result["current_phase"] == 7
        assert result["image_skipped"] is True
        assert result["pending_tool_call_id"] is None
