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
        assert choice == "{not-json}"
        assert prompt == ""

    def test_parse_choice_response_preserves_dict_and_plain_string(self):
        """dict 직접 입력 / plain string 옵션 — 기존 분기 보존 (회귀 가드)."""
        from app.agent_runtime.builder_v3.nodes._helpers import (
            parse_choice_response,
        )

        c1, p1 = parse_choice_response({"choice": "SKIP", "prompt": "x"})
        assert c1 == "skip"
        assert p1 == "x"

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


CARD = "6f1c1b2e-3c9a-4a7e-9d65-0f6f6d2b8a11"
OTHER_CARD = "00000000-0000-0000-0000-000000000001"
OUTFIT = {
    "tint": "#7cbcf0",
    "shape": "normal",
    "top": "sprout",
    "head": "beret",
    "face": "glasses",
    "neck": "scarf",
    "hand": "magnifier",
}
PENDING = {"card_id": CARD, "appearance": OUTFIT}


def _upload(card_id: str = CARD, **changes: str) -> str:
    from app.services.agent_image_paths import builder_render_name

    return builder_render_name(card_id, {**OUTFIT, **changes}, 1)


def _confirm(**override: object) -> str:
    import json

    body = {
        "choice": "confirm",
        "card_id": CARD,
        "appearance": OUTFIT,
        "upload_id": _upload(),
        "capture_version": 1,
        **override,
    }
    return json.dumps(body)


class TestParseAvatarResponse:
    def _parse(self, response: object, *stored: str):
        from app.agent_runtime.builder_v3.nodes._helpers import parse_avatar_response

        return parse_avatar_response(response, CARD, has_upload=stored.__contains__)

    def test_links_the_upload_of_the_confirmed_outfit(self):
        parsed = self._parse(_confirm(), _upload())
        assert parsed is not None
        assert parsed["appearance"] == OUTFIT
        assert (parsed["upload_id"], parsed["capture_version"], parsed["uploaded"]) == (
            _upload(),
            1,
            True,
        )

    def test_confirms_an_outfit_changed_on_the_card(self):
        upload = _upload(tint="#f0d264", hand="book")
        parsed = self._parse(
            _confirm(
                card_id=CARD.upper(),
                appearance={**OUTFIT, "tint": "#F0D264", "hand": "book"},
                upload_id=upload,
            ),
            upload,
        )
        assert parsed is not None
        assert parsed["card_id"] == CARD
        assert parsed["appearance"] == {**OUTFIT, "tint": "#f0d264", "hand": "book"}
        assert (parsed["upload_id"], parsed["uploaded"]) == (upload, True)

    @pytest.mark.parametrize(
        ("override", "stored"),
        [
            ({"upload_id": _upload(head="crown")}, _upload(head="crown")),
            ({"upload_id": _upload(OTHER_CARD)}, _upload(OTHER_CARD)),
            ({"upload_id": "../../agent"}, "../../agent"),
            ({}, None),
            ({"upload_id": None, "capture_version": None}, _upload()),
        ],
    )
    def test_saves_the_outfit_without_an_unmatched_upload(self, override, stored):
        parsed = self._parse(_confirm(**override), stored)
        assert parsed is not None
        assert parsed["appearance"] == OUTFIT
        assert (parsed["upload_id"], parsed["capture_version"], parsed["uploaded"]) == (
            None,
            None,
            False,
        )

    @pytest.mark.parametrize(
        "response",
        [
            _confirm(card_id=OTHER_CARD),
            _confirm(choice="regenerate"),
            _confirm(appearance={**OUTFIT, "hand": "sword"}),
            _confirm(capture_version=99),
            '{"choice": "another"}',
            "skip",
        ],
    )
    def test_rejects_stale_or_malformed_answers(self, response):
        assert self._parse(response, _upload()) is None

    def test_reads_the_cancelled_card(self):
        cancelled = self._parse('{"choice": "skip", "cancelled": true}')
        assert cancelled == {"choice": "skip", "cancelled": True}


def test_avatar_interrupt_projects_the_card_onto_the_respond_action():
    from app.agent_runtime.ag_ui_v1_interrupt_payload import interrupt_fields

    raw = {"type": "avatar_proposal", "moldy_builder_review": True, "phase": 6, **PENDING}
    review = builder_review_payload(raw)
    assert review is not None
    assert review == {
        "action_requests": [{"name": "avatar_proposal", "args": {"phase": 6, **PENDING}}],
        "review_configs": [{"action_name": "avatar_proposal", "allowed_decisions": ["respond"]}],
    }
    public = interrupt_fields(raw)
    assert public["reason"] == "moldy.tool_approval"
    assert public["metadata"]["moldy"]["action_requests"] == review["action_requests"]


@pytest.fixture
def legacy_graph(monkeypatch, tmp_path):
    from app.config import settings
    from tests.builder_avatar_support import BuilderDriver, stub_builder

    monkeypatch.setattr(settings, "agent_image_dir", str(tmp_path))
    stub_builder(monkeypatch)
    return BuilderDriver()


def _previous_graph(driver, entry):
    from langgraph.graph import StateGraph

    from app.agent_runtime.builder_v3.nodes import phase6_image
    from app.agent_runtime.builder_v3.state import BuilderState

    previous = StateGraph(BuilderState)
    previous.add_node("phase6_choice_propose", phase6_image.phase6_choice_propose)
    previous.add_node("phase6_choice_wait", phase6_image.phase6_choice_wait)
    previous.add_node("phase6_image_generate", phase6_image.phase6_image_generate)
    previous.add_node("phase6_image_approval", phase6_image.phase6_image_approval)
    previous.set_entry_point(entry)
    previous.add_edge("phase6_choice_propose", "phase6_choice_wait")
    previous.add_edge("phase6_choice_wait", "phase6_image_generate")
    previous.add_edge("phase6_image_generate", "phase6_image_approval")
    return previous.compile(checkpointer=driver.graph.checkpointer)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("node", "choice", "after"),
    [
        ("phase6_choice_wait", "generate", "phase6_avatar_wait"),
        ("phase6_choice_wait", "skip", "phase8_build_wait"),
        ("phase6_image_approval", "confirm", "phase8_build_wait"),
        ("phase6_image_approval", "regenerate", "phase6_avatar_wait"),
        ("phase6_image_approval", "skip", "phase8_build_wait"),
    ],
)
async def test_waiting_legacy_cards_resume_into_the_avatar_flow(legacy_graph, node, choice, after):
    from typing import cast

    from app.agent_runtime.builder_v3.nodes._helpers import make_pending_tool_card
    from app.agent_runtime.builder_v3.state import BuilderState
    from tests.builder_avatar_support import PROPOSED, base_state

    kind = "image_choice" if node == "phase6_choice_wait" else "image_approval"
    url = "/api/builder/s/image/old.png" if kind == "image_approval" else None
    messages, call_id = make_pending_tool_card(kind, {"phase": 6, "image_url": url})
    previous = _previous_graph(legacy_graph, node)
    state = base_state(
        messages=messages, image_skipped=False, pending_tool_call_id=call_id, image_url=url
    )
    pending = legacy_graph.waiting(
        await previous.ainvoke(cast(BuilderState, state), legacy_graph.config)
    )
    assert pending["type"] == kind
    assert await legacy_graph.next_nodes() == (node,)
    assert len(await legacy_graph.open_cards(kind)) == 1
    result = await legacy_graph.run({"choice": choice, "prompt": "p"})
    assert await legacy_graph.next_nodes() == (after,)
    assert await legacy_graph.open_cards(kind) == []
    values = await legacy_graph.values()
    if after == "phase6_avatar_wait":
        assert legacy_graph.waiting(result)["appearance"] == PROPOSED
        assert values["image_url"] is None
        return
    draft = values["draft_config"]
    assert "avatar" not in draft
    assert draft["image_url"] == (url if choice == "confirm" else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("node", ["phase6_choice_propose", "phase6_image_generate"])
async def test_legacy_checkpoint_goes_directly_to_avatar_proposal(legacy_graph, node):
    from langgraph.graph import START

    from tests.builder_avatar_support import PROPOSED, base_state

    previous = _previous_graph(legacy_graph, node)
    await previous.aupdate_state(
        legacy_graph.config,
        base_state(image_skipped=False, last_revision_message="cute moldy"),
        as_node=START,
    )
    assert tuple((await previous.aget_state(legacy_graph.config)).next) == (node,)
    pending = legacy_graph.waiting(await legacy_graph.run())
    assert pending["type"] == "avatar_proposal"
    assert pending["appearance"] == PROPOSED
    assert await legacy_graph.next_nodes() == ("phase6_avatar_wait",)
    assert await legacy_graph.open_cards("image_choice") == []
    assert await legacy_graph.open_cards("image_approval") == []
