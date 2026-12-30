"""Every place that builds or resolves a chat model has a reviewed guardrail decision.

The guardrail middleware only sees agent runs (plan §3.4.1). A model call made elsewhere
sends whatever it builds straight to the provider, so a new call site must be reviewed here:
guarded (and how), or left out (and why).
"""

from __future__ import annotations

import ast

import pytest

from tests.app_sources import app_sources_with
from tests.gateway_calls import Call, calls

MODEL_ENTRY_POINTS = frozenset(
    {
        "role_model",
        "role_route",
        "system_route",
        "probe_chat",
        "probe_http",
        "list_provider_models",
        "send_once",
        "raw_chat",
        "embedding",
        "metered_guard",
        "chat_model",
        "guard_for_call",
        "service_guard",
        "create_chat_model",
        "graph_model",
        "build_candidate",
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
    "agent_runtime/prepared_run_inputs.py": "only materializes a pinned and authorized lease",
    "agent_runtime/runtime/gateway_chat.py": "binds the run, payer and exact provider route",
    "credentials/tester.py": "connection test without conversation content",
    "llm_gateway/credentials.py": "selects a route and binds its payment ledger",
    "llm_gateway/adapters.py": "single guarded attempt for probes or an authorized caller",
    "llm_gateway/moderation.py": "content inspection with its own input and cost policy",
    "llm_gateway/system_chat.py": "the system role has already checked the prompt",
    "llm_gateway/transports/__init__.py": "chooses the transport for a guarded request",
    "services/chat/image_description_provider.py": "authorizes the exact attachment before sending",
    "services/memory_embedder.py": "embeds previously authorized personal memory content",
    "services/model_test.py": "connection test with a fixed prompt",
    "services/model_discovery.py": "single provider catalog query without conversation content",
    "agent_runtime/runtime_agent_preparation.py": "uses the existing private Assistant policy",
    "agent_runtime/runtime_preparation_skill_builder.py": "Moldy skill authoring prompts",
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
    "services/assistant_conversation.py": "selects the Assistant system model without invoking it",
    "services/workflow_editor_conversation.py": "loads workflow system model configuration only",
    "agent_runtime/skill_builder/agent.py": "left out: skill builder (Moldy's prompts)",
    "services/skill_builder_hidden_agent.py": "left out: skill builder (Moldy's prompts)",
    "routers/skill_builder_support.py": "left out: skill builder availability check",
    "services/conversation_agent_context.py": "left out: skill builder conversation context",
    "agent_runtime/builder/sub_agents/helpers.py": "left out: agent builder (Moldy's prompts)",
    "routers/skill_evaluations_support.py": "left out: skill evaluation availability check",
    "skills/intake/paid.py": "approved private evaluation with a cost reservation",
    "skills/intake/paid_transport.py": "asks the approved question on the reserved attempt",
    "skills/intake/evaluation_gateway.py": "sends the approved question that its caller built",
    "skills/intake/agent_transport.py": "sends the approved evaluation step on its reservation",
    "skills/intake/evaluation_send.py": "binds the approved route and its reserved attempt",
    "services/memory_consolidation.py": "left out: the person's own checked memories in, "
    "ids and actions out (plan 15, 5.6)",
    "workflows/ai_edit.py": "left out: workflow AI editing, the person's own request and "
    "draft in (Moldy's prompt), edit commands the server applies and checks out (W5)",
    "workflows/node_steps.py": "left out: workflow llm/decision steps on the system model, "
    "the runner's own published template in (earlier values fenced as data), a schema-checked "
    "answer out (workflow-nodes-plan N3); agent steps keep their agents' guardrails",
}


def _call_sites() -> set[str]:
    return {
        module
        for module, source in app_sources_with(MODEL_ENTRY_POINTS)
        if any(call.name in MODEL_ENTRY_POINTS for call in calls(source))
    }


def test_every_model_call_site_has_a_guardrail_decision() -> None:
    sites = _call_sites()

    unreviewed = sorted(sites - set(REVIEWED))
    assert not unreviewed, (
        f"review guardrail coverage (plan §3.4.1) and add to REVIEWED: {unreviewed}"
    )
    assert not sorted(set(REVIEWED) - sites), "REVIEWED lists call sites that no longer exist"


_MODEL_EXCEPTIONS = {
    "services/image_model_wire.py": "Image generation reserves its own quote",
    "seed/system_skill_packages/image-generation/scripts/generate_image.py": "Reserved skill cost",
    "guardrails/": "Guardrails own the cost and deadline",
    "conversation_gate/korean_detector.py": "The language detector uses the guardrail budget",
}

_FACTORIES = {
    "create_chat_model",
    "create_chat_model_for_test",
    "create_chat_model_with_fallback",
    "create_lease_chat_model",
    "init_chat_model",
    "ChatOpenAI",
    "ChatAnthropic",
    "ChatGoogleGenerativeAI",
    "OpenAI",
    "AsyncOpenAI",
    "Anthropic",
    "AsyncAnthropic",
}
_SDK_CLIENTS = {
    "openai.Client",
    "openai.AsyncClient",
    "anthropic.Client",
    "anthropic.AsyncClient",
    "google.genai.Client",
}
_SDK_SENDS = {
    ".chat.completions.create",
    ".chat.completions.stream",
    ".chat.completions.parse",
    ".responses.stream",
    ".messages.stream",
    ".models.list",
    ".embeddings.create",
    ".responses.create",
    ".messages.create",
    ".models.generate_content",
    ".models.generate_content_stream",
    ".moderations.create",
    ".images.generate",
}
_ENDPOINTS = {
    "/chat/completions",
    "/v1/messages",
    "/models",
    "/api/tags",
    "/v1/responses",
    "/embeddings",
    "/moderations",
    ":generateContent",
    ":streamGenerateContent",
    "/images/generations",
}


def _raw_send(call: Call) -> bool:
    if any(call.target.endswith(suffix) for suffix in _SDK_SENDS):
        return True
    if call.name not in {"get", "post", "request", "stream", "send", "urlopen", "build_request"}:
        return False
    if call.target in {"router.get", "router.post"}:
        return False
    return any(
        value.split("?")[0].rstrip("/").endswith(endpoint)
        if endpoint == "/models"
        else endpoint in value
        for value in call.literals
        for endpoint in _ENDPOINTS
    )


_WIRES = {
    "image_client": {
        ("services/image_model_connection.py", "send"),
        ("skills/execution/skill_adapters/apimaster.py", "send"),
        ("skills/execution/skill_adapters/apimaster.py", "_lookup"),
    },
    "send_image_description": {("services/chat/image_description_provider.py", "attempt")},
}


def _outside_model_gateway(module: str, source: str) -> list[int]:
    if (
        module.startswith("llm_gateway/")
        or module in _MODEL_EXCEPTIONS
        or any(module.startswith(path) for path in _MODEL_EXCEPTIONS if path.endswith("/"))
    ):
        return []
    client_factories = {
        ("agent_runtime/model_client_cache.py", "moderation_clients"): {
            "openai.OpenAI",
            "openai.AsyncOpenAI",
        },
        ("agent_runtime/lease_google_chat_model.py", "validate_environment"): {
            "google.genai.Client"
        },
        ("agent_runtime/lease_owned_model_client.py", "_client"): {"anthropic.Client"},
        ("agent_runtime/lease_owned_model_client.py", "_async_client"): {"anthropic.AsyncClient"},
    }
    return [
        call.node.lineno
        for call in calls(source)
        if _raw_send(call)
        or (call.name in _WIRES and (module, call.scope) not in _WIRES[call.name])
        or (
            (call.name in _FACTORIES or call.target in _SDK_CLIENTS)
            and call.target not in client_factories.get((module, call.scope), set())
        )
    ]


@pytest.mark.parametrize(
    "source",
    [
        "from app.agent_runtime.model_factory import create_chat_model as make\nmake()",
        "from openai import AsyncOpenAI as API\nclient = API()",
        "import anthropic as sdk\nclient = sdk.Client()",
        "invoke = getattr(models, 'init_chat_model')\ninvoke('any')",
        "client.responses.create(model=name)",
        "chat = client.chat.completions.stream\nchat(messages=data)",
        "from app.llm_gateway.image_description_wire import send_image_description as send\nsend()",
        "from app.services.image_model_wire import image_client as client\nclient()",
        "url = base + '/v1/messages'\nclient.post(url)",
        "def submit():\n    url = f'{base}/chat/completions'\n    httpx.post(url=url)",
        "wire = 'https://example.invalid/embeddings'\ncopy = wire\nclient.post(copy)",
        "from openai import AsyncClient as Provider\nProvider()",
        "client.models.list()",
        "response = httpx.get('https://example.invalid/v1/models')",
        "url = f'{origin}/models'\nresponse = await client.get(url)",
        "api.chat.completions.create(messages=data)",
        "send = api.embeddings.create\nsend(input=text)",
        "httpx.post(f'{base}/chat/completions', json=body)",
        "client.stream('POST', base + '/v1/messages')",
    ],
)
def test_model_calls_are_detected_even_through_aliases(source: str) -> None:
    assert _outside_model_gateway("services/other.py", source)


def test_model_sends_use_a_gateway_transport() -> None:
    names = _FACTORIES | _ENDPOINTS | set(_WIRES) | {"openai", "anthropic", "genai"}
    names.update(suffix.split(".")[1] for suffix in _SDK_SENDS)
    direct = {
        module: lines
        for module, source in app_sources_with(names)
        if (lines := _outside_model_gateway(module, source))
    }
    assert not direct, f"모델 생성과 전송을 app/llm_gateway/로 옮기세요. {direct}"


_SDKS = (
    "langchain_openai",
    "langchain_anthropic",
    "langchain_google_genai",
    "openai",
    "anthropic",
    "google.genai",
    "google.generativeai",
    "requests",
)
_SDK_FILES = {
    "llm_gateway/errors.py": "sorts provider errors for the gateway",
    "llm_gateway/moderation.py": "names the type of a metered moderation answer",
    "agent_runtime/model_factory.py": "builds the model that a gateway transport sends with",
    "agent_runtime/model_provider_builders.py": "sets the options of that model",
    "agent_runtime/model_provider_registry.py": "names the class of that model",
    "agent_runtime/gateway_cost.py": "reads the price that comes with the answer of that model",
    "agent_runtime/model_client_cache.py": "keeps the moderation clients that the gateway meters",
    "agent_runtime/room_moderation.py": "admits each moderation request of a room",
    "agent_runtime/lease_owned_model_client.py": "binds the clients of a lease to its permit",
    "agent_runtime/lease_google_chat_model.py": "binds the Google client of a lease to its permit",
    "agent_runtime/lease_provider_retry_policy.py": "recognizes provider errors",
    "agent_runtime/stream_retry_policy.py": "recognizes provider errors",
    "agent_runtime/runtime/stream_guard.py": "recognizes provider errors",
    "agent_runtime/run_error_codes.py": "recognizes provider errors",
    "conversation_gate/model_middleware.py": "recognizes the class of the model it guards",
    "services/model_input_limits.py": "reads the input limits that each library lists",
}


def _sdk_imports(source: str) -> set[str]:
    names = {
        name
        for node in ast.walk(ast.parse(source))
        for name in (
            [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else [f"{node.module}.{alias.name}" for alias in node.names]
            if isinstance(node, ast.ImportFrom) and not node.level
            else []
        )
    }
    for call in calls(source):
        if call.name in {"import_module", "__import__"}:
            names |= call.literals
    return {name for name in names if f"{name}.".startswith(tuple(f"{sdk}." for sdk in _SDKS))}


@pytest.mark.parametrize(
    "source",
    [
        "from langchain_openai import AzureChatOpenAI",
        "from langchain_openai import OpenAIEmbeddings as Embeddings",
        "from langchain_openai.chat_models.base import BaseChatOpenAI",
        "import langchain_anthropic.chat_models as models",
        "from google import genai",
        "from google.genai import Client",
        "import google.generativeai as genai",
        "def ask():\n    from openai import AzureOpenAI",
        "from requests import Session",
        "import json, requests",
        "import importlib\nimportlib.import_module('anthropic')",
        "from importlib import import_module as load\nload('langchain_google_genai.llms')",
    ],
)
def test_a_provider_sdk_import_is_identified(source: str) -> None:
    assert _sdk_imports(source)


@pytest.mark.parametrize(
    "source",
    [
        "from app.schemas.openai import Answer",
        "from .requests import Body",
        "from google.auth import default",
        "import openai_schema",
        "provider = 'openai'",
    ],
)
def test_a_similar_name_is_not_a_provider_sdk(source: str) -> None:
    assert not _sdk_imports(source)


def test_provider_sdks_are_imported_by_reviewed_files_only() -> None:
    imports = {
        module: sorted(names)
        for module, source in app_sources_with({sdk.rsplit(".", 1)[-1] for sdk in _SDKS})
        if (names := _sdk_imports(source))
    }
    unreviewed = {module: names for module, names in imports.items() if module not in _SDK_FILES}
    assert not unreviewed, (
        "모델은 app/llm_gateway/, 외부 도구는 app/tool_gateway/를 거쳐 부르세요. "
        f"공급자 SDK와 requests를 직접 쓰는 파일: {unreviewed}"
    )
    assert not set(_SDK_FILES) - set(imports), (
        "SDK를 더 쓰지 않는 파일은 _SDK_FILES에서 지우세요. "
        f"{sorted(set(_SDK_FILES) - set(imports))}"
    )


def test_local_model_file_names_do_not_request_a_provider_catalog() -> None:
    assert not _outside_model_gateway("services/documents.py", "pins.get('/models/model.onnx')")
