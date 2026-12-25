"""Builder v3 단위 테스트.

- 그래프 토폴로지 도달성 검증
- BuilderState/Todos 헬퍼 검증
- image_gen public_url/resolve_local_path round-trip
- 통합: graph.astream end-to-end (mocked LLMs)
"""

from __future__ import annotations

import json
import re
from contextlib import asynccontextmanager

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agent_runtime.builder_v3 import image_gen
from app.agent_runtime.builder_v3.graph import build_graph, get_node_targets
from app.agent_runtime.builder_v3.state import (
    PHASE_DEFINITIONS,
    initial_todos,
)
from app.agent_runtime.builder_v3.todos import (
    PHASE_TIMELINE_TOOL,
    build_timeline_messages,
    mark_completed_through,
    update_phase_status,
)
from app.exceptions import AppError


def test_phase_definitions_count():
    assert len(PHASE_DEFINITIONS) == 8
    assert [p["id"] for p in PHASE_DEFINITIONS] == list(range(1, 9))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "choice", ["실행 보조 기능 추천", "미들웨어 추천", "실행 규칙 추천", "Middleware"]
)
async def test_middleware_revision_accepts_current_and_saved_labels(monkeypatch, choice):
    from app.agent_runtime.builder_v3.nodes import router

    def answer(payload):
        assert "실행 보조 기능 추천" in payload["options"]
        return choice

    monkeypatch.setattr(router, "interrupt", answer)
    command = await router.router({})
    assert command.goto == "phase4_recommend_middlewares"
    assert PHASE_DEFINITIONS[3]["name"] == "실행 보조 기능 추천"


@pytest.mark.asyncio
async def test_middleware_card_keeps_the_phase_and_explains_the_empty_choice(monkeypatch):
    from app.agent_runtime.builder_v3.nodes import phase4_middlewares
    from app.schemas.builder import AgentCreationIntent

    async def no_recommendations(*args):
        return []

    monkeypatch.setattr(phase4_middlewares, "recommend_middlewares", no_recommendations)
    intent = AgentCreationIntent(
        agent_name="Research Agent",
        agent_name_ko="조사 도우미",
        agent_description="자료를 조사하고 정리하는 에이전트",
        primary_task_type="자료 조사",
        use_cases=["자료 조사"],
    )
    result = await phase4_middlewares.phase4_recommend_middlewares({"intent": intent.model_dump()})
    tool = result["messages"][0].tool_calls[0]
    assert tool["id"] == result["pending_tool_call_id"]
    assert tool["args"]["phase"] == 4
    assert tool["args"]["item_kind"] == "middleware"
    assert tool["args"]["title"] == "실행 보조 기능 추천"
    assert "추천할 실행 보조 기능이 없어요" in tool["args"]["summary"]


def test_initial_todos_all_pending():
    todos = initial_todos()
    assert len(todos) == 8
    assert all(t["status"] == "pending" for t in todos)


def test_update_phase_status_only_changes_target():
    todos = initial_todos()
    new = update_phase_status(todos, 3, "in_progress")
    assert new[2]["status"] == "in_progress"
    assert all(t["status"] == "pending" for i, t in enumerate(new) if i != 2)
    assert all(t["status"] == "pending" for t in todos)


def test_mark_completed_through():
    todos = initial_todos()
    new = mark_completed_through(todos, 4)
    statuses = [t["status"] for t in new]
    assert statuses[:4] == ["completed"] * 4
    assert all(s == "pending" for s in statuses[4:])


def test_build_timeline_messages_returns_pair():
    state = {"todos": initial_todos()}
    msgs, todos = build_timeline_messages(state, intro_text="hi")  # type: ignore[arg-type]
    assert len(msgs) == 2
    assert msgs[0].tool_calls[0]["name"] == PHASE_TIMELINE_TOOL
    assert msgs[1].name == PHASE_TIMELINE_TOOL
    assert len(todos) == 8


def test_graph_compiles():
    g = build_graph()
    compiled = g.compile()
    assert compiled is not None


def test_graph_contains_all_phases():
    """8-phase 노드 + router가 모두 등록됨 (propose+wait 분리 패턴 포함)."""
    g = build_graph()
    expected = {
        "phase1_init",
        "phase2_analyze_intent",
        "phase2_intent_wait",
        "phase3_recommend_tools",
        "phase3_approval",
        "phase4_recommend_middlewares",
        "phase4_approval",
        "phase5_generate_prompt",
        "phase5_approval",
        "phase6_choice_propose",
        "phase6_choice_wait",
        "phase6_image_generate",
        "phase6_image_approval",
        "phase6_avatar_propose",
        "phase6_avatar_wait",
        "phase7_save",
        "phase8_propose",
        "phase8_build_wait",
        "router",
    }
    actual = set(g.nodes.keys())
    assert expected <= actual


def test_node_targets_topology_consistent():
    """각 노드의 가능한 next 노드가 실제 그래프 노드 집합 내에 있어야 한다."""
    targets = get_node_targets()
    g = build_graph()
    valid_nodes = set(g.nodes.keys()) | {"__end__"}

    for source, dests in targets.items():
        assert source in g.nodes
        for dest in dests:
            assert dest in valid_nodes or str(dest) == "__end__"


def test_phase_order_enforced_by_topology():
    """Phase 8 도달 시 반드시 Phase 1-7을 거쳐야 한다 (위상학적 검증).

    그래프의 정방향 edge 추적 — phase8_build_wait에 도달하려면 어떤 경로든 1~7 노드를 통과.
    """
    targets = get_node_targets()

    sources_to_phase1 = [src for src, dests in targets.items() if "phase1_init" in dests]
    assert sources_to_phase1 == []

    assert "router" in targets["phase8_build_wait"]
    assert "phase2_analyze_intent" in targets["router"]
    assert "phase6_avatar_propose" in targets["router"]
    assert "phase6_choice_propose" not in targets["router"]
    assert targets["phase6_choice_propose"] == {"phase6_avatar_propose"}
    assert targets["phase6_image_generate"] == {"phase6_avatar_propose"}
    assert targets["phase5_approval"] == {"phase5_generate_prompt", "phase6_avatar_propose"}


def test_image_public_url_format():
    url = image_gen.public_url_for("session-abc", "test.png")
    assert url == "/api/builder/session-abc/image/test.png"


def test_image_resolve_path_traversal_safe():
    result = image_gen.resolve_local_path("session-abc", "../../etc/passwd")
    assert result is None


@pytest.mark.asyncio
async def test_phase2_to_phase3_with_intent_confirmed_via_resume(monkeypatch):
    """Phase 2 ask_user → resume → intent_confirmed=True → Phase 3 도달.

    LLM 호출은 monkeypatch로 mock. interrupt → Command(resume) 흐름 검증.
    """
    from app.agent_runtime.builder_v3 import graph as graph_module
    from app.agent_runtime.builder_v3.nodes import phase2_intent
    from app.schemas.builder import AgentCreationIntent

    fake_intent = AgentCreationIntent(
        agent_name="Custom Agent",
        agent_name_ko="맞춤 에이전트",
        agent_description="사용자 요청에 따라 생성된 에이전트: x",
        primary_task_type="x",
        use_cases=["x"],
    )

    async def _fake_analyze(req: str):
        return fake_intent

    async def _fake_suggest(req: str):
        return ["옵션 A", "옵션 B", "옵션 C"]

    monkeypatch.setattr(phase2_intent, "analyze_intent", _fake_analyze)
    monkeypatch.setattr(phase2_intent, "_suggest_name_options", _fake_suggest)

    from app.agent_runtime.builder_v3.nodes import phase3_tools

    async def _fake_recommend_tools(intent, catalog):
        return []

    monkeypatch.setattr(phase3_tools, "recommend_tools", _fake_recommend_tools)

    saver = InMemorySaver()
    compiled = graph_module.compile_graph(checkpointer=saver)
    config = {"configurable": {"thread_id": "test-thread-1"}}

    initial = {
        "messages": [],
        "user_request": "테스트 요청",
        "session_id": "test-session-1",
        "current_phase": 1,
        "tools_catalog": [],
        "middlewares_catalog": [],
        "default_model_name": "",
    }

    result = await compiled.ainvoke(initial, config=config)
    assert "__interrupt__" in result
    interrupts = result["__interrupt__"]
    assert any(
        (intr.value.get("type") if isinstance(intr.value, dict) else None) == "ask_user"
        for intr in interrupts
    )

    result2 = await compiled.ainvoke(Command(resume="옵션 A"), config=config)
    assert "__interrupt__" in result2
    state = await compiled.aget_state(config)
    assert state.values.get("intent_confirmed") is True
    assert state.values["intent"]["agent_name_ko"] == "옵션 A"
    msgs = state.values.get("messages") or []
    has_recommendation = any(
        any(
            tc.get("name") == "recommendation_approval"
            for tc in (getattr(m, "tool_calls", None) or [])
        )
        for m in msgs
    )
    assert has_recommendation, "Phase 3 recommendation_approval 카드가 emit되어야 함"


@pytest.mark.asyncio
async def test_phase2_question_flow_payload_and_structured_resume(monkeypatch):
    """Phase 2 ask_user v2는 3개 이상 질문을 제공하고 JSON 응답을 intent에 반영한다."""
    from app.agent_runtime.builder_v3 import graph as graph_module
    from app.agent_runtime.builder_v3.nodes import phase2_intent
    from app.schemas.builder import AgentCreationIntent

    fake_intent = AgentCreationIntent(
        agent_name="Research Agent",
        agent_name_ko="리서치 에이전트",
        agent_description="자료를 조사하고 정리하는 에이전트",
        primary_task_type="자료 조사",
        use_cases=["자료 조사"],
    )

    async def _fake_analyze(req: str):
        return fake_intent

    async def _fake_suggest(req: str):
        return ["리서치봇", "조사도우미", "자료요약가"]

    monkeypatch.setattr(phase2_intent, "analyze_intent", _fake_analyze)
    monkeypatch.setattr(phase2_intent, "_suggest_name_options", _fake_suggest)

    from app.agent_runtime.builder_v3.nodes import phase3_tools

    async def _fake_recommend_tools(intent, catalog):
        return []

    monkeypatch.setattr(phase3_tools, "recommend_tools", _fake_recommend_tools)

    saver = InMemorySaver()
    compiled = graph_module.compile_graph(checkpointer=saver)
    config = {"configurable": {"thread_id": "test-thread-question-flow"}}

    result = await compiled.ainvoke(
        {
            "messages": [],
            "user_request": "조사 에이전트를 만들어줘",
            "session_id": "test-session-question-flow",
            "current_phase": 1,
            "tools_catalog": [],
            "middlewares_catalog": [],
            "default_model_name": "",
        },
        config=config,
    )

    interrupt_payload = next(
        intr.value for intr in result["__interrupt__"] if isinstance(intr.value, dict)
    )
    assert interrupt_payload["type"] == "ask_user"
    assert interrupt_payload["mode"] == "question_flow"
    assert len(interrupt_payload["questions"]) == 3
    assert not any(q["id"] == "identity_mode" for q in interrupt_payload["questions"])

    response = {
        "mode": "question_flow",
        "answers": {
            "agent_name": ["리서치봇"],
            "response_tone": ["professional"],
            "output_style": ["detailed"],
        },
        "labels": {
            "agent_name": "리서치봇",
            "response_tone": "전문적으로",
            "output_style": "자세한 설명",
        },
    }
    await compiled.ainvoke(Command(resume=json.dumps(response, ensure_ascii=False)), config=config)

    state = await compiled.aget_state(config)
    assert state.values.get("intent_confirmed") is True
    assert state.values["intent"]["agent_name_ko"] == "리서치봇"
    assert state.values["intent"]["response_tone"] == "전문적으로"
    assert state.values["intent"]["output_style"] == "자세한 설명"
    assert state.values["intent"]["identity_mode"] == "per_user"


def test_phase7_draft_copies_identity_mode():
    from app.agent_runtime.builder_v3.nodes.phase7_save import _build_draft

    draft = _build_draft(
        {
            "intent": {
                "agent_name": "Research Agent",
                "agent_name_ko": "리서치 에이전트",
                "agent_description": "자료를 조사하는 에이전트",
                "primary_task_type": "자료 조사",
                "use_cases": ["자료 조사"],
                "identity_mode": "fixed",
            },
            "tools": [],
            "middlewares": [],
            "system_prompt": "You research.",
            "default_model_name": "GPT-4o",
        }
    )

    assert draft.identity_mode == "fixed"


def test_phase8_error_routes_to_end_not_router():
    """phase8_build_wait에서 confirm 실패(error_message set)면 END로 가야 한다.

    routing 함수만 단위 테스트.
    """
    from langgraph.graph import END

    from app.agent_runtime.builder_v3.graph import _route_after_phase8_build_wait

    assert _route_after_phase8_build_wait({"completed": True}) == END
    assert _route_after_phase8_build_wait({"error_message": "fail"}) == END
    assert _route_after_phase8_build_wait({"completed": False}) == "router"
    assert _route_after_phase8_build_wait({}) == "router"


def test_route_after_approval_factory():
    """phase 3/4/5 approval routing factory 검증."""
    from app.agent_runtime.builder_v3.graph import _route_after_approval

    route = _route_after_approval("phase4", "phase3_recommend")
    assert route({"last_revision_message": "다시"}) == "phase3_recommend"
    assert route({"last_revision_message": None}) == "phase4"
    assert route({}) == "phase4"


@pytest.fixture
def builder_images(monkeypatch, tmp_path):
    from app.config import settings

    monkeypatch.setattr(settings, "agent_image_dir", str(tmp_path))
    return tmp_path


@pytest.mark.asyncio
async def test_phase6_always_proposes_an_avatar_without_an_image_provider(
    monkeypatch, builder_images
):
    from tests.builder_avatar_support import (
        PROPOSED,
        REASON,
        SESSION_ID,
        BuilderDriver,
        stub_builder,
    )

    tasks = stub_builder(monkeypatch)
    driver = BuilderDriver()
    await driver.seed("phase5_approval")
    pending = driver.waiting(await driver.run())

    (card,) = await driver.open_cards()
    assert card["session_id"] == SESSION_ID and card["agent_name"] == "디자이너"
    assert card["appearance"] == PROPOSED and card["reason"] == REASON
    assert pending == {
        "type": "avatar_proposal",
        "moldy_builder_review": True,
        "phase": 6,
        "card_id": card["card_id"],
        "appearance": PROPOSED,
    }
    assert "베레모(office)" not in tasks[0] and "beret(베레모, office)" in tasks[0]
    assert "#5fd6b4" in tasks[0]
    assert await driver.next_nodes() == ("phase6_avatar_wait",)


@pytest.mark.asyncio
async def test_late_upload_of_an_earlier_card_is_never_linked(monkeypatch, builder_images):
    from tests.builder_avatar_support import (
        BuilderDriver,
        answer,
        confirm,
        store_upload,
        stub_builder,
    )

    second = {
        "tint": "#b49ce0",
        "shape": "tall",
        "top": "flower",
        "head": "headphones",
        "face": "none",
        "neck": "tie",
        "hand": "book",
        "reason": "음악",
    }
    stub_builder(
        monkeypatch,
        {
            "tint": "#7cbcf0",
            "shape": "normal",
            "top": "sprout",
            "head": "beret",
            "face": "glasses",
            "neck": "scarf",
            "hand": "magnifier",
        },
        second,
    )
    driver = BuilderDriver()
    await driver.seed("phase5_approval")
    card_a = driver.waiting(await driver.run())
    card_b = driver.waiting(await driver.run(answer("another", card_a)))
    assert card_b["card_id"] != card_a["card_id"]
    assert [card["card_id"] for card in await driver.open_cards()] == [card_b["card_id"]]
    assert (await driver.values())["avatar_excluded"] == [card_a["appearance"]]

    late = await store_upload(card_a["card_id"], card_a["appearance"])
    still = driver.waiting(await driver.run(confirm(card_a, late)))
    assert still == card_b

    await driver.run(confirm(card_b, late))
    values = await driver.values()
    assert values["avatar_appearance"] == card_b["appearance"]
    assert values["avatar_uploaded"] is False and values["avatar_upload_id"] is None
    assert values["draft_config"]["avatar"] == {
        "appearance": card_b["appearance"],
        "upload_id": None,
        "capture_version": None,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("edited", [False, True])
async def test_confirm_saves_the_look_chosen_on_the_card_and_moves_on(
    monkeypatch, builder_images, edited: bool
):
    from tests.builder_avatar_support import (
        EDITED,
        PROPOSED,
        BuilderDriver,
        confirm,
        store_upload,
        stub_builder,
    )

    stub_builder(monkeypatch)
    driver = BuilderDriver()
    await driver.seed("phase5_approval")
    card = driver.waiting(await driver.run())
    look = EDITED if edited else PROPOSED
    upload = await store_upload(card["card_id"], look)
    await driver.run(confirm(card, upload, appearance=look))
    values = await driver.values()
    assert values["draft_config"]["avatar"] == {
        "appearance": look,
        "upload_id": upload,
        "capture_version": 1,
    }
    assert await driver.next_nodes() == ("phase8_build_wait",)
    assert await driver.open_cards() == []
    (closed,) = [
        json.loads(message.content)
        for message in values["messages"]
        if getattr(message, "type", None) == "tool" and message.name == "avatar_proposal"
    ]
    assert closed == {"choice": "confirm", "appearance": look}


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["proposed_look", "earlier_card"])
async def test_confirm_never_links_a_picture_of_something_else(
    monkeypatch, builder_images, source: str
):
    from tests.builder_avatar_support import (
        EDITED,
        BuilderDriver,
        answer,
        confirm,
        store_upload,
        stub_builder,
    )

    stub_builder(monkeypatch)
    driver = BuilderDriver()
    await driver.seed("phase5_approval")
    card = driver.waiting(await driver.run())
    if source == "earlier_card":
        other = await store_upload(card["card_id"], EDITED)
        card = driver.waiting(await driver.run(answer("another", card)))
    else:
        other = await store_upload(card["card_id"], card["appearance"])
    await driver.run(confirm(card, other, appearance=EDITED))
    values = await driver.values()
    assert values["avatar_appearance"] == EDITED
    assert values["avatar_uploaded"] is False and values["avatar_upload_id"] is None
    assert values["draft_config"]["avatar"] == {
        "appearance": EDITED,
        "upload_id": None,
        "capture_version": None,
    }


@pytest.mark.asyncio
async def test_skip_saves_the_session_default_and_cancel_saves_nothing(monkeypatch, builder_images):
    from tests.builder_avatar_support import (
        SESSION_DEFAULT,
        BuilderDriver,
        answer,
        store_upload,
        stub_builder,
    )

    stub_builder(monkeypatch)
    driver = BuilderDriver()
    await driver.seed("phase5_approval")
    card = driver.waiting(await driver.run())
    await store_upload(card["card_id"], card["appearance"])
    await driver.run(answer("skip", card))
    values = await driver.values()
    assert values["draft_config"]["avatar"] == {
        "appearance": SESSION_DEFAULT,
        "upload_id": None,
        "capture_version": None,
    }
    assert values["image_url"] is None
    closed = [
        message.content
        for message in values["messages"]
        if getattr(message, "type", None) == "tool" and message.name == "avatar_proposal"
    ]
    assert [json.loads(text) for text in closed] == [
        {"choice": "skip", "appearance": SESSION_DEFAULT}
    ]

    driver = BuilderDriver()
    await driver.seed("phase5_approval")
    card = driver.waiting(await driver.run())
    await driver.run(json.dumps({"choice": "skip", "cancelled": True}))
    values = await driver.values()
    assert values["avatar_appearance"] is None
    assert "avatar" not in values["draft_config"]
    assert await driver.open_cards() == []


@pytest.mark.asyncio
async def test_failed_selection_shows_the_session_default(monkeypatch, builder_images):
    from tests.builder_avatar_support import SESSION_DEFAULT, BuilderDriver, confirm, stub_builder

    stub_builder(monkeypatch, ValueError("no json"))
    driver = BuilderDriver()
    await driver.seed("phase5_approval")
    pending = driver.waiting(await driver.run())
    (card,) = await driver.open_cards()
    assert card["appearance"] is None and card["reason"] is None
    assert pending["appearance"] == SESSION_DEFAULT
    await driver.run(confirm(pending, None))
    assert (await driver.values())["avatar_appearance"] == SESSION_DEFAULT


@pytest.mark.asyncio
async def test_another_proposal_after_a_failed_selection_changes_the_default_tint(
    monkeypatch, builder_images
):
    from tests.builder_avatar_support import SESSION_DEFAULT, BuilderDriver, answer, stub_builder

    stub_builder(monkeypatch, ValueError("no json"))
    driver = BuilderDriver()
    await driver.seed("phase5_approval")
    first = driver.waiting(await driver.run())
    assert first["appearance"] == SESSION_DEFAULT
    second = driver.waiting(await driver.run(answer("another", first)))
    (card,) = await driver.open_cards()
    assert card["card_id"] == second["card_id"] != first["card_id"]
    assert second["appearance"] != SESSION_DEFAULT
    assert second["appearance"] == {**SESSION_DEFAULT, "tint": second["appearance"]["tint"]}
    assert card["appearance"] == second["appearance"] and card["reason"] is None
    third = driver.waiting(await driver.run(answer("another", second)))
    assert third["appearance"] not in (first["appearance"], second["appearance"])


@pytest.mark.asyncio
async def test_a_failed_selection_after_a_model_pick_keeps_the_plain_default(monkeypatch):
    from app.agent_runtime.builder_v3.nodes import phase6_avatar

    session = "11111111-2222-4333-8444-555555555555"
    plain = phase6_avatar.default_appearance(session)
    picked = {**plain, "head": "crown"}

    async def fail(_state, _excluded, _hint):
        return None

    monkeypatch.setattr(phase6_avatar, "_select", fail)
    update = await phase6_avatar.phase6_avatar_propose(
        {"session_id": session, "avatar_excluded": [picked]}
    )
    assert update["avatar_proposal"] == {"appearance": None, "reason": None}
    texts = [str(getattr(m, "content", "")) for m in update["messages"]]
    assert any("기본 모습을 보여 드립니다" in t for t in texts)
    assert not any("색만 바꿔" in t for t in texts)


@pytest.mark.asyncio
async def test_a_new_card_forgets_the_previous_card_upload(monkeypatch):
    from app.agent_runtime.builder_v3.nodes import phase6_avatar

    look = {"tint": "#5fd6b4", "shape": "normal", "top": "sprout", "head": "none"}
    look |= {"face": "none", "neck": "none", "hand": "none"}

    async def pick(_state, _excluded, _hint):
        return look, None

    monkeypatch.setattr(phase6_avatar, "_select", pick)
    update = await phase6_avatar.phase6_avatar_propose(
        {
            "session_id": "11111111-2222-4333-8444-555555555555",
            "avatar_appearance": look,
            "avatar_upload_id": "old-card-r1",
            "avatar_uploaded": True,
            "avatar_capture_version": 1,
            "image_url": "/old.png",
            "image_skipped": True,
            "avatar_card_id": "old-card",
        }
    )
    assert update["avatar_card_id"] not in (None, "", "old-card")
    assert update["avatar_appearance"] is None
    assert update["avatar_upload_id"] is None
    assert update["avatar_uploaded"] is False
    assert update["avatar_capture_version"] is None
    assert update["image_url"] is None
    assert update["image_skipped"] is False


@pytest.mark.asyncio
async def test_selection_drops_unknown_values_and_avoids_taken_outfits(monkeypatch, builder_images):
    from tests.builder_avatar_support import PROPOSED, BuilderDriver, stub_builder

    tasks = stub_builder(
        monkeypatch,
        {**PROPOSED, "head": "tiara", "tint": "#123456"},
        existing=[{**PROPOSED, "head": "none", "tint": "#68c9a6"}],
    )
    driver = BuilderDriver()
    await driver.seed("phase5_approval")
    pending = driver.waiting(await driver.run())
    assert len(tasks) == 2
    assert pending["appearance"] == {**PROPOSED, "head": "none", "tint": "#5fd6b4"}

    stub_builder(monkeypatch, PROPOSED, existing=[PROPOSED])
    driver = BuilderDriver()
    await driver.seed("phase5_approval")
    pending = driver.waiting(await driver.run())
    assert pending["appearance"] == {**PROPOSED, "tint": "#b49ce0"}

    hand_only = {
        "tint": "#9aa3ad",
        "shape": "mini",
        "top": "none",
        "head": "none",
        "face": "none",
        "neck": "none",
        "hand": "mug",
    }
    stub_builder(monkeypatch, hand_only)
    driver = BuilderDriver()
    await driver.seed("phase5_approval")
    pending = driver.waiting(await driver.run())
    assert pending["appearance"] == {**hand_only, "face": "glasses"}


def test_avatar_pick_drops_items_that_cannot_be_worn_together(monkeypatch):
    from app.agent_runtime.builder_v3.nodes import phase6_avatar

    monkeypatch.setattr(
        phase6_avatar,
        "INCOMPATIBLE",
        {
            "top/flower": ("head/crown",),
            "head/crown": ("top/flower",),
            "face/glasses": ("hand/mug",),
            "hand/mug": ("face/glasses",),
        },
    )
    fallback = {"tint": "#68c9a6", "shape": "normal", "top": "sprout", "head": "none"}
    fallback |= {"face": "none", "neck": "none", "hand": "none"}
    look = {"tint": "#5fd6b4", "shape": "tall", "top": "flower", "head": "crown"}
    look |= {"face": "none", "neck": "scarf", "hand": "none"}
    picked = phase6_avatar._pick(look, fallback)
    assert picked is not None
    outfit, _reason = picked
    assert outfit == {**look, "head": "none"}

    hand_only = {"tint": "#9aa3ad", "shape": "mini", "top": "none", "head": "none"}
    hand_only |= {"face": "none", "neck": "none", "hand": "mug"}
    picked = phase6_avatar._pick(hand_only, fallback)
    assert picked is not None
    outfit, _reason = picked
    assert outfit == {**hand_only, "face": "sunglasses"}
    assert "함께 고를 수 없는 조합: face/glasses + hand/mug, head/crown + top/flower" in (
        phase6_avatar._catalog_text()
    )


def test_avatar_pick_accepts_ported_work_items_in_the_raw_answer():
    from app.agent_runtime.builder_v3.nodes import phase6_avatar

    assert phase6_avatar.ITEM_LABELS["head"]["tassel-square"] == ("학사모", "work")
    fallback = {"tint": "#68c9a6", "shape": "normal", "top": "sprout", "head": "none"}
    fallback |= {"face": "none", "neck": "none", "hand": "none"}
    look = {"tint": "#5fd6b4", "shape": "tall", "top": "none", "head": "tassel-square"}
    look |= {"face": "halfmoon", "neck": "none", "hand": "none"}
    picked = phase6_avatar._pick(
        {**look, "head": "Tassel-Square", "reason": " 졸업 담당 "}, fallback
    )
    assert picked == (look, "졸업 담당")

    headset = {**look, "head": "headphones", "face": "stage-mic"}
    picked = phase6_avatar._pick(headset, fallback)
    assert picked is not None
    assert picked[0] == {**headset, "face": "none"}
    text = phase6_avatar._catalog_text()
    assert "tassel-square(학사모, work)" in text
    assert "face/stage-mic + head/headphones" in text


def test_avatar_pick_adds_a_face_item_to_a_new_hand_prop():
    from app.agent_runtime.builder_v3.nodes import phase6_avatar

    assert phase6_avatar.ITEM_LABELS["hand"]["calculator"] == ("계산기", "work")
    fallback = {"tint": "#68c9a6", "shape": "normal", "top": "sprout", "head": "none"}
    fallback |= {"face": "none", "neck": "none", "hand": "none"}
    hand_only = {"tint": "#ffaf85", "shape": "normal", "top": "none", "head": "none"}
    hand_only |= {"face": "none", "neck": "none", "hand": "calculator"}
    picked = phase6_avatar._pick(hand_only, fallback)
    assert picked is not None
    outfit, _reason = picked
    assert outfit == {**hand_only, "face": "glasses"}
    assert "calculator(계산기, work)" in phase6_avatar._catalog_text()

    with_pouch = {**hand_only, "neck": "coin-pouch"}
    picked = phase6_avatar._pick(with_pouch, fallback)
    assert picked is not None
    assert picked[0] == with_pouch


def test_avatar_pick_accepts_ported_general_items_in_the_raw_answer():
    from app.agent_runtime.builder_v3.nodes import phase6_avatar

    assert phase6_avatar.ITEM_LABELS["head"]["hare-bonnet"] == ("산토끼 보닛", "general")
    assert phase6_avatar.ITEM_LABELS["face"]["aviator"] == ("비행사 선글라스", "general")
    fallback = {"tint": "#68c9a6", "shape": "normal", "top": "sprout", "head": "none"}
    fallback |= {"face": "none", "neck": "none", "hand": "none"}
    look = {"tint": "#b49ce0", "shape": "chubby", "top": "none", "head": "hare-bonnet"}
    look |= {"face": "aviator", "neck": "none", "hand": "none"}
    picked = phase6_avatar._pick(
        {**look, "head": "Hare-Bonnet", "face": "AVIATOR", "reason": " 들판 안내 "}, fallback
    )
    assert picked == (look, "들판 안내")
    text = phase6_avatar._catalog_text()
    assert "hare-bonnet(산토끼 보닛, general)" in text
    assert "aviator(비행사 선글라스, general)" in text


@pytest.mark.asyncio
async def test_router_image_revision_reaches_the_avatar_step(monkeypatch, builder_images):
    from app.agent_runtime.builder_v3.nodes import router

    async def classify(_message: str) -> str:
        return "phase6_avatar_propose"

    monkeypatch.setattr(router, "_classify_target", classify)
    command = await router.router({"last_revision_message": "모자를 바꿔 줘"})
    assert command.goto == "phase6_avatar_propose"

    monkeypatch.setattr(router, "interrupt", lambda _payload: "에이전트 아바타")
    command = await router.router({})
    assert command.goto == "phase6_avatar_propose"


async def _approve_creation(monkeypatch, failure: Exception) -> tuple[dict, list[str]]:
    from app.agent_runtime.builder_v3.nodes import phase8_build

    saved: list[str] = []

    @asynccontextmanager
    async def _failing_session(*_args, **_kwargs):
        raise failure
        yield

    async def _save(_state, message: str) -> None:
        saved.append(message)

    monkeypatch.setattr(phase8_build, "state_tenant", lambda _state: None)
    monkeypatch.setattr(phase8_build, "tenant_session", _failing_session)
    monkeypatch.setattr(phase8_build, "interrupt", lambda _payload: {"approved": True})
    monkeypatch.setattr(phase8_build, "_persist_error", _save)
    return await phase8_build.phase8_build_wait({"pending_tool_call_id": "tc1"}), saved


@pytest.mark.asyncio
async def test_an_unexpected_creation_failure_is_explained_without_its_raw_text(
    monkeypatch, caplog
):
    raw = "(sqlite3.OperationalError) no such table: agents at internal.example.test"

    result, saved = await _approve_creation(monkeypatch, RuntimeError(raw))

    texts = [str(message.content) for message in result["messages"]]
    assert saved == [result["error_message"]] == ["에이전트를 만드는 중에 문제가 생겼습니다."]
    assert len(texts) == 2 and all(saved[0] in text for text in texts)
    assert not any("internal.example.test" in text for text in texts)
    assert raw in caplog.text


@pytest.mark.asyncio
async def test_a_creation_failure_written_for_people_is_kept(monkeypatch):
    guidance = "사용할 모델을 먼저 등록해 주세요."

    result, saved = await _approve_creation(monkeypatch, AppError("MODEL_REQUIRED", guidance))

    assert saved == [result["error_message"]] == [guidance]
    assert all(guidance in str(message.content) for message in result["messages"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_text", "korean"),
    [
        ("Build me an agent that summarizes English news every morning.", False),
        ("Build an agent named 서울 that checks the weather every morning.", False),
        ("Make a bot named 뉴스봇", False),
        ("AWS EC2 S3 cost report 만들어 줘", True),
        ("GitHub Pull Request Review 자동 요약", True),
        ("Summary of the daily news for me 에이전트 만들어 줘", True),
        ("LangGraph docs에서 release note를 찾아 매일 요약해 줘", True),
    ],
)
async def test_default_names_and_description_follow_the_language_of_the_request(
    monkeypatch, request_text, korean
):
    from app.agent_runtime.builder.sub_agents import intent_analyzer
    from app.agent_runtime.builder_v3.nodes import phase2_intent

    async def _broken(*_args, **_kwargs):
        raise ValueError("no JSON")

    monkeypatch.setattr(phase2_intent, "invoke_with_json_retry", _broken)
    monkeypatch.setattr(intent_analyzer, "invoke_with_json_retry", _broken)

    names = await phase2_intent._suggest_name_options(request_text)
    intent = await intent_analyzer.analyze_intent(request_text)
    resumed = phase2_intent._fallback_name_options({"user_request": request_text})
    description = intent.agent_description.replace(request_text, "")

    shown = [*names, *resumed, intent.agent_name_ko, description]
    assert len(names) == 3 and resumed
    assert all(bool(re.search("[가-힣]", text)) is korean for text in shown), shown
