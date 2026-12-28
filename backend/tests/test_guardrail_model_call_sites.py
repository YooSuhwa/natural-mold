"""Every place that builds or resolves a chat model has a reviewed guardrail decision.

The guardrail middleware only sees agent runs (plan §3.4.1). A model call made elsewhere
sends whatever it builds straight to the provider, so a new call site must be reviewed here:
guarded (and how), or left out (and why).
"""

from __future__ import annotations

import ast

from tests.app_sources import app_sources_with

MODEL_ENTRY_POINTS = frozenset(
    {
        "create_chat_model",
        "auxiliary_chat",
        "create_chat_model_for_test",
        "create_chat_model_with_fallback",
        "create_lease_chat_model",
        "resolve_system_model",
        "build_skill_builder_chat_model",
    }
)

REVIEWED: dict[str, str] = {
    "tool_gateway/descriptions.py": "guarded: reviewed labels only, Korean search text out",
    "llm_gateway/credentials.py": "transport for an auxiliary call on rollback",
    "services/run_model_routing.py": "guarded: the agent's llm_send check before classification",
    "llm_gateway/transports/direct.py": "transport only: the caller that built the messages "
    "keeps its own decision",
    "llm_gateway/transports/agentgateway.py": "transport only: the caller that built the "
    "messages keeps its own decision",
    "services/moldy_private_turn.py": "guarded: inspect_text on entry and reply, "
    "session-bound policy rechecked before release, text only",
    "services/room_request_routing.py": "guarded: recipient scope and Room text gate",
    "services/room_routing_model.py": "guarded: checked input and a validated routing decision",
    "agent_runtime/runtime/models.py": "agent runs: GuardrailMiddleware + guarded summarizer",
    "services/followup_service.py": "guarded: _guarded_transcript applies the agent's rules",
    "agent_runtime/assistant/assistant_agent.py": "left out: assistant panel, not an agent run",
    "agent_runtime/runtime_agent_preparation.py": "uses the existing private Assistant policy",
    "services/assistant_conversation.py": "selects the Assistant system model without invoking it",
    "services/workflow_editor_conversation.py": "loads workflow system model configuration only",
    "agent_runtime/skill_builder/agent.py": "left out: skill builder (Moldy's prompts)",
    "services/skill_builder_hidden_agent.py": "left out: skill builder (Moldy's prompts)",
    "routers/skill_builder_support.py": "left out: skill builder availability check",
    "services/conversation_agent_context.py": "left out: skill builder conversation context",
    "agent_runtime/builder/sub_agents/helpers.py": "left out: agent builder (Moldy's prompts)",
    "routers/skill_evaluations_support.py": "left out: skill evaluation availability check",
    "skills/intake/paid.py": "approved private evaluation with a cost reservation",
    "services/model_test.py": "left out: fixed test prompt, no user content",
    "agent_runtime/prepared_run_inputs.py": "lease runs: a guardrail falls back to default",
    "services/memory_consolidation.py": "left out: the person's own checked memories in, "
    "ids and actions out (plan 15, 5.6)",
    "workflows/ai_edit.py": "left out: workflow AI editing, the person's own request and "
    "draft in (Moldy's prompt), edit commands the server applies and checks out (W5)",
    "workflows/node_steps.py": "left out: workflow llm/decision steps on the system model, "
    "the runner's own published template in (earlier values fenced as data), a schema-checked "
    "answer out (workflow-nodes-plan N3); agent steps keep their agents' guardrails",
}


def _call_sites() -> set[str]:
    found: set[str] = set()
    for module, source in app_sources_with(MODEL_ENTRY_POINTS):
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if name in MODEL_ENTRY_POINTS:
                found.add(module)
    return found


def test_every_model_call_site_has_a_guardrail_decision() -> None:
    sites = _call_sites()

    unreviewed = sorted(sites - set(REVIEWED))
    assert not unreviewed, (
        f"review guardrail coverage (plan §3.4.1) and add to REVIEWED: {unreviewed}"
    )
    assert not sorted(set(REVIEWED) - sites), "REVIEWED lists call sites that no longer exist"
