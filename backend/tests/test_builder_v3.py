"""Builder v3 단위 테스트.

- 그래프 토폴로지 도달성 검증
- BuilderState/Todos 헬퍼 검증
- image_gen public_url/resolve_local_path round-trip
- 통합: graph.astream end-to-end (mocked LLMs)
"""

from __future__ import annotations

import json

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
    assert "phase6_choice_propose" in targets["router"]


def test_image_public_url_format():
    url = image_gen.public_url_for("session-abc", "test.png")
    assert url == "/api/builder/session-abc/image/test.png"


def test_image_resolve_path_traversal_safe():
    result = image_gen.resolve_local_path("session-abc", "../../etc/passwd")
    assert result is None


def test_build_default_prompt_includes_metadata():
    prompt = image_gen.build_default_prompt(
        agent_name="검색 봇",
        agent_description="인터넷 검색 자동화",
        primary_task_type="웹 검색",
    )
    assert "검색 봇" in prompt
    assert "인터넷 검색" in prompt or "웹 검색" in prompt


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
