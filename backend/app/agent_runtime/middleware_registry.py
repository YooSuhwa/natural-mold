"""Middleware registry for AI agent middleware configuration.

Defines 22 middleware types that can be attached to agents.
Actual langchain.agents.middleware imports are deferred — if the package
is not yet installed, build_middleware_instances() returns an empty list.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from typing import Any

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Registry: 22 middleware definitions
# ---------------------------------------------------------------------------

MIDDLEWARE_REGISTRY: dict[str, dict[str, Any]] = {
    # ---- context (3) ----
    "summarization": {
        "name": "SummarizationMiddleware",
        "display_name": "대화 자동 요약",
        "description": "토큰 한계에 도달하면 대화 히스토리를 자동 요약합니다",
        "category": "context",
        "config_schema": {
            "trigger": {
                "type": "tuple",
                "default": ["tokens", 4000],
                "description": "요약 트리거 조건 (tokens/messages, 값)",
            },
            "keep": {
                "type": "tuple",
                "default": ["messages", 20],
                "description": "요약 시 유지할 메시지 수",
            },
            "model": {
                "type": "string",
                "default": "openai:gpt-5.4-mini",
                "description": "요약에 사용할 모델",
            },
        },
        "provider_specific": None,
    },
    "context_editing": {
        "name": "ContextEditingMiddleware",
        "display_name": "컨텍스트 정리",
        "description": "오래된 도구 결과를 정리하여 컨텍스트 윈도우를 관리합니다",
        "category": "context",
        "config_schema": {},
        "provider_specific": None,
    },
    "filesystem": {
        "name": "FilesystemMiddleware",
        "display_name": "파일시스템 접근",
        "description": "에이전트에 파일 읽기/쓰기/편집 도구를 제공합니다",
        "category": "context",
        "config_schema": {},
        "provider_specific": None,
    },
    # ---- planning (2) ----
    "todo_list": {
        "name": "TodoListMiddleware",
        "display_name": "작업 계획 및 추적",
        "description": "에이전트가 복잡한 작업을 계획하고 진행 상황을 추적합니다",
        "category": "planning",
        "config_schema": {},
        "provider_specific": None,
    },
    "subagent": {
        "name": "SubAgentMiddleware",
        "display_name": "서브에이전트 위임",
        "description": "전문 서브에이전트에 작업을 위임하여 복잡한 작업을 분업합니다",
        "category": "planning",
        "config_schema": {},
        "provider_specific": None,
    },
    # ---- safety (3) ----
    "human_in_the_loop": {
        "name": "HumanInTheLoopMiddleware",
        "display_name": "사용자 승인 게이트",
        "description": "위험한 도구 실행 전 사용자 승인을 요청합니다",
        "category": "safety",
        "config_schema": {
            "interrupt_on": {
                "type": "object",
                "default": {},
                "description": "승인이 필요한 도구 목록 (도구명: true)",
            },
        },
        "provider_specific": None,
    },
    "pii": {
        "name": "PIIMiddleware",
        "display_name": "PII 보호",
        "description": "개인식별정보(이메일, 신용카드, IP 등)를 감지하고 마스킹합니다",
        "category": "safety",
        # Guardrails (company/agent settings) replace it; the picker hides superseded types
        # and a guardrail rule covering the same value takes over at run time.
        "superseded_by": "guardrails",
        # langchain 1.3 PIIMiddleware는 pii_type 단일값만 받는다(이전엔 자동 다중감지).
        # 기본은 ``email``로 두고, 다중 감지가 필요한 사용자는 미들웨어를 여러 번 등록.
        "config_schema": {
            "pii_type": {
                "type": "string",
                "default": "email",
                "description": "감지할 PII 종류 (email | credit_card | ip | mac_address | url)",
            },
            "strategy": {
                "type": "string",
                "default": "redact",
                "description": "감지 시 처리 방식 (block | redact | mask | hash)",
            },
        },
        "provider_specific": None,
    },
    "shell_tool": {
        "name": "ShellToolMiddleware",
        "display_name": "쉘 명령어 실행",
        "description": "에이전트에 영속 쉘 세션을 제공합니다",
        "category": "safety",
        # The stock policy runs commands on the server host as the app's own user.
        "disabled_reason": "host_execution",
        "config_schema": {},
        "provider_specific": None,
    },
    # ---- reliability (7) ----
    "llm_tool_selector": {
        "name": "LLMToolSelectorMiddleware",
        "display_name": "도구 자동 선택",
        "description": "LLM이 관련 도구만 선택하여 정확도를 향상시킵니다",
        "category": "reliability",
        "config_schema": {},
        "provider_specific": None,
    },
    "model_call_limit": {
        "name": "ModelCallLimitMiddleware",
        "display_name": "모델 호출 제한",
        "description": "LLM 호출 횟수를 제한하여 무한 루프를 방지합니다",
        "category": "reliability",
        "config_schema": {
            "thread_limit": {
                "type": "integer",
                "default": 100,
                "description": "스레드당 최대 모델 호출 횟수",
            },
            "run_limit": {
                "type": "integer",
                "default": 5,
                "description": "실행당 최대 모델 호출 횟수",
            },
            "exit_behavior": {
                "type": "string",
                "default": "end",
                "description": "제한 초과 시 동작 (end/error)",
            },
        },
        "provider_specific": None,
    },
    "tool_retry": {
        "name": "ToolRetryMiddleware",
        "display_name": "도구 재시도",
        "description": "도구 실패 시 지수 백오프로 자동 재시도합니다",
        "category": "reliability",
        "config_schema": {
            "max_retries": {
                "type": "integer",
                "default": 3,
                "description": "최대 재시도 횟수",
            },
        },
        "provider_specific": None,
    },
    "tool_call_limit": {
        "name": "ToolCallLimitMiddleware",
        "display_name": "도구 호출 제한",
        "description": "도구 호출 횟수를 제한합니다",
        "category": "reliability",
        # ToolCallLimitMiddleware takes run_limit / thread_limit; a stored ``limit``
        # (the old key) is read as run_limit in build_middleware_instances.
        "config_schema": {
            "run_limit": {
                "type": "integer",
                "default": 20,
                "description": "실행당 최대 도구 호출 횟수",
            },
            "exit_behavior": {
                "type": "string",
                "default": "continue",
                "description": "제한 초과 시 동작 (continue: 막힌 호출을 알리고 계속, end, error)",
            },
        },
        "provider_specific": None,
    },
    "model_fallback": {
        "name": "ModelFallbackMiddleware",
        "display_name": "모델 자동 전환",
        "description": "주 모델 실패 시 대체 모델로 자동 전환합니다",
        "category": "reliability",
        # Fallback runs from the agent's fallback model list; this entry is never read.
        "disabled_reason": "agent_fallback_models",
        "config_schema": {
            "fallback_model": {
                "type": "string",
                "default": "openai:gpt-5.4",
                "description": "대체 모델 식별자",
            },
        },
        "provider_specific": None,
    },
    "model_retry": {
        "name": "ModelRetryMiddleware",
        "display_name": "모델 호출 재시도",
        "description": "LLM 호출 실패 시 지수 백오프로 재시도합니다",
        "category": "reliability",
        "config_schema": {
            "max_retries": {
                "type": "integer",
                "default": 2,
                "description": "최대 재시도 횟수",
            },
        },
        "provider_specific": None,
    },
    "file_search": {
        "name": "FilesystemFileSearchMiddleware",
        "display_name": "파일 검색",
        "description": "대용량 문서에서 glob/grep 검색 기능을 제공합니다",
        "category": "reliability",
        # It searches a directory on the server disk (root_path). The agent's workspace
        # already has the filesystem glob/grep tools, so it never runs.
        "disabled_reason": "workspace_files",
        "config_schema": {},
        "provider_specific": None,
    },
    "llm_tool_emulator": {
        "name": "LLMToolEmulator",
        "display_name": "도구 에뮬레이터",
        "description": "LLM으로 도구 실행을 에뮬레이션합니다 (테스트용)",
        "category": "reliability",
        # Replaces real tool results with model-written ones, on an env-key default model.
        "disabled_reason": "test_only",
        "config_schema": {},
        "provider_specific": None,
    },
    # ---- provider-specific (6) ----
    "anthropic_prompt_caching": {
        "name": "AnthropicPromptCachingMiddleware",
        "display_name": "Anthropic 프롬프트 캐싱",
        "description": "시스템 프롬프트를 캐시하여 최대 75% 비용을 절감합니다",
        "category": "provider",
        "config_schema": {},
        "provider_specific": "anthropic",
    },
    "anthropic_memory": {
        "name": "StateClaudeMemoryMiddleware",
        "display_name": "Anthropic 지속 메모리",
        "description": "Anthropic의 지속 메모리 기능을 활용합니다",
        "category": "provider",
        "config_schema": {},
        "provider_specific": "anthropic",
    },
    "anthropic_bash_tool": {
        "name": "ClaudeBashToolMiddleware",
        "display_name": "Anthropic Bash 도구",
        "description": "Claude 모델에서 Bash 명령어 실행을 지원합니다",
        "category": "provider",
        "disabled_reason": "host_execution",
        "config_schema": {},
        "provider_specific": "anthropic",
    },
    "anthropic_file_search": {
        "name": "StateFileSearchMiddleware",
        "display_name": "Anthropic 파일 검색",
        "description": "Claude 모델에서 대용량 문서 검색을 지원합니다",
        "category": "provider",
        "config_schema": {},
        "provider_specific": "anthropic",
    },
    "anthropic_text_editor": {
        "name": "StateClaudeTextEditorMiddleware",
        "display_name": "Anthropic 텍스트 편집기",
        "description": "Claude 모델에서 텍스트 편집 도구를 지원합니다",
        "category": "provider",
        "config_schema": {},
        "provider_specific": "anthropic",
    },
    "openai_moderation": {
        "name": "OpenAIModerationMiddleware",
        "display_name": "OpenAI 콘텐츠 모더레이션",
        "description": "GPT 모델에서 콘텐츠 안전성을 검사합니다",
        "category": "provider",
        "config_schema": {},
        "provider_specific": "openai",
    },
}

# Map middleware type key → class name for dynamic import
_CLASS_MAP: dict[str, str] = {k: v["name"] for k, v in MIDDLEWARE_REGISTRY.items()}

_MODULE_MAP: dict[str, str] = {
    "anthropic_prompt_caching": "langchain_anthropic.middleware",
    "anthropic_memory": "langchain_anthropic.middleware",
    "anthropic_bash_tool": "langchain_anthropic.middleware",
    "anthropic_file_search": "langchain_anthropic.middleware",
    "anthropic_text_editor": "langchain_anthropic.middleware",
    "openai_moderation": "langchain_openai.middleware",
}


def _patched_llm_tool_selector_class() -> type | None:
    """Return a patched LLMToolSelectorMiddleware that normalizes response format.

    ADR-004: deepagents가 {"const": "name"} 정규화를 내부 처리하지 않음.
    GPT-4o + llm_tool_selector 조합 시 패치 없으면 깨짐. 유지 필요.

    GPT-4o sometimes returns {"const": "tool_name"} objects instead of plain
    "tool_name" strings when using structured output with const schemas.
    This subclass normalizes both formats before processing.
    """
    try:
        from langchain.agents.middleware import LLMToolSelectorMiddleware
    except (ImportError, ModuleNotFoundError):
        return None

    class PatchedLLMToolSelectorMiddleware(LLMToolSelectorMiddleware):
        def _process_selection_response(
            self,
            response: dict[str, Any],
            available_tools: list[Any],
            valid_tool_names: list[str],
            request: Any,
            **kwargs: Any,
        ) -> list[Any]:
            # Normalize {"const": "name"} objects to plain "name" strings
            if "tools" in response:
                normalized = []
                for item in response["tools"]:
                    if isinstance(item, dict) and "const" in item:
                        normalized.append(item["const"])
                    elif isinstance(item, str):
                        normalized.append(item)
                    else:
                        normalized.append(str(item))
                response = {**response, "tools": normalized}
            return super()._process_selection_response(  # type: ignore[misc]
                response, available_tools, valid_tool_names, request, **kwargs
            )

    return PatchedLLMToolSelectorMiddleware


def _resolve_middleware_class(middleware_type: str) -> type | None:
    """Attempt to import a middleware class from its owning package.

    Returns None if the package is not installed or the class is unavailable.
    """
    # Use patched version for llm_tool_selector
    if middleware_type == "llm_tool_selector":
        return _patched_llm_tool_selector_class()

    class_name = _CLASS_MAP.get(middleware_type)
    if not class_name:
        return None
    try:
        import importlib

        module = importlib.import_module(
            _MODULE_MAP.get(middleware_type, "langchain.agents.middleware")
        )
        return getattr(module, class_name, None)
    except (ImportError, ModuleNotFoundError):
        return None


def _coerce_tuple_params(params: dict[str, Any], config_schema: dict[str, Any]) -> dict[str, Any]:
    """Convert list values back to tuples for parameters declared as tuple type."""
    result = dict(params)
    for key, schema in config_schema.items():
        if schema.get("type") == "tuple" and key in result and isinstance(result[key], list):
            result[key] = tuple(result[key])
    return result


def _delegation_aware_retry(retry_on: Any) -> Callable[[Exception], bool]:
    from langchain.agents.middleware._retry import should_retry_exception
    from langgraph.errors import GraphInterrupt

    from app.agent_runtime.stream_retry_policy import delegation_retry_stopped

    def predicate(exc: Exception) -> bool:
        if isinstance(exc, GraphInterrupt) or delegation_retry_stopped(exc):
            return False
        return retry_on is None or should_retry_exception(exc, retry_on)

    return predicate


def build_middleware_instances(middleware_configs: list[dict[str, Any]]) -> list:
    """Build middleware instances from a list of config dicts.

    Each dict must have:
      - "type": middleware registry key (e.g. "summarization")
      - "params": optional dict of constructor kwargs

    Returns a list of middleware instances. If langchain.agents.middleware
    is not importable, returns an empty list.
    """
    instances: list = []
    for config in middleware_configs:
        middleware_type = config.get("type", "")
        params = config.get("params", {})

        registry_entry = MIDDLEWARE_REGISTRY.get(middleware_type)
        if not registry_entry:
            logger.warning("Unknown middleware type: %s", middleware_type)
            continue
        if registry_entry.get("disabled_reason"):
            # Stored before the type was disabled: the run goes on without it.
            logger.warning("Middleware '%s' is disabled. Skipping.", middleware_type)
            continue

        cls = _resolve_middleware_class(middleware_type)
        if cls is None:
            logger.warning(
                "Middleware class for '%s' not available. Skipping.",
                middleware_type,
            )
            continue

        coerced = _coerce_tuple_params(params, registry_entry.get("config_schema", {}))
        if middleware_type == "tool_call_limit":
            if "limit" in coerced:
                # Stored before run_limit: the old single limit counted calls per run.
                legacy_limit = coerced.pop("limit")
                coerced.setdefault("run_limit", legacy_limit)
            if "thread_limit" in coerced:
                # A thread-only limit stays one: the default run_limit could exceed it.
                coerced.setdefault("run_limit", None)
        # langchain 1.3 미들웨어 시그니처 변경 대응:
        # config_schema에 default가 있는데 params에 누락된 키는 default로 채운다.
        # ``ModelCallLimitMiddleware`` 는 thread_limit/run_limit 중 하나가 반드시
        # 필요하고, ``PIIMiddleware`` 는 ``pii_type`` 이 positional required다.
        for key, schema in registry_entry.get("config_schema", {}).items():
            if key not in coerced and "default" in schema:
                coerced[key] = schema["default"]

        # tool_retry: GraphInterrupt는 정상적인 HiTL 시그널이므로
        # 재시도하지 않고 re-raise하여 그래프 일시정지가 정상 전파되도록 함
        if middleware_type == "tool_retry":
            from langgraph.errors import GraphInterrupt

            def _on_failure_reraise_interrupt(exc: Exception) -> str:
                if isinstance(exc, GraphInterrupt):
                    raise exc
                return f"Tool failed after retries: {exc}"

            coerced["retry_on"] = _delegation_aware_retry(coerced.get("retry_on"))
            coerced.setdefault("on_failure", _on_failure_reraise_interrupt)

        # model_retry: a provider's policy refusal is neither resent nor reworded as a
        # failure; it propagates to the refusal chain, which answers it with a notice.
        if middleware_type == "model_retry":
            from app.agent_runtime.runtime.model_refusal import (
                classify_refusal,
                resending_refused_request,
            )

            def _retry_unless_refused(exc: Exception) -> bool:
                return not resending_refused_request.get() and classify_refusal(exc) is None

            def _on_failure_reraise_refusal(exc: Exception) -> str:
                if resending_refused_request.get() or classify_refusal(exc) is not None:
                    raise exc
                return f"Model call failed after retries with {type(exc).__name__}: {exc}"

            coerced.setdefault("retry_on", _retry_unless_refused)
            coerced.setdefault("on_failure", _on_failure_reraise_refusal)

        try:
            instances.append(cls(**coerced))
        except Exception:
            logger.exception("Failed to instantiate middleware '%s'", middleware_type)
    return instances


def provider_middleware_types(provider: str) -> tuple[str, ...]:
    """Middleware a provider requires in addition to the Deep Agents stack.

    None today: Deep Agents injects Anthropic prompt caching, and OpenAI moderation is an
    opt-in catalog entry that runs on the agent's own OpenAI credential
    (``runtime.models._with_moderation_clients``).
    """
    del provider
    return ()


def get_provider_middleware(provider: str) -> list:
    """Return auto-applied middleware instances for a given model provider."""
    types = provider_middleware_types(provider)
    if not types:
        return []
    return build_middleware_instances([{"type": t, "params": {}} for t in types])


# deepagents/create_deep_agent()가 자동 추가하는 미들웨어 타입.
# 사용자 설정에서 중복 추가하면 AssertionError가 발생하므로 카탈로그/실행 시 제외.
DEEPAGENT_AUTO_INJECTED_TYPES: frozenset[str] = frozenset(
    {
        "filesystem",
        "subagent",
        "summarization",
        "anthropic_prompt_caching",
    }
)


# Deep Agents 0.7부터 TodoListMiddleware는 기본 주입되지 않는다. Moldy는
# 기존 todo stream 계약과 delete 없는 filesystem 표면을 build_agent()에서 직접
# 주입한다. 이 타입들은 사용자 설정으로 재인스턴스화하면 안 되며, 카탈로그의
# ``exclude_builtin`` 보기에서도 숨긴다.
MOLDY_COMPAT_INJECTED_TYPES: frozenset[str] = frozenset(
    {
        "todo_list",
        "filesystem",
    }
)


# 본 set 의 항목은 ``build_middleware_instances`` 경로를 우회한다. executor 가
# 도구별 정책을 읽어 DeepAgents top-level ``interrupt_on`` 으로 변환하고,
# create_deep_agent() 가 표준 HumanInTheLoopMiddleware 경로를 구성한다.
# 사용자가 카탈로그에서 추가하면 ``cfg.middleware_configs`` 에 들어가지만
# build 단계에서는 제외되어 중복 인스턴스화를 피한다.
EXPLICITLY_INSTANTIATED_TYPES: frozenset[str] = frozenset(
    {
        "human_in_the_loop",
        "model_fallback",
    }
)


# Build 단계에서 제외되는 모든 타입 — deepagents auto + Moldy compat + explicit.
# ``_prepare_agent`` 의 ``filtered_mw`` 가 사용자 ``middleware_configs`` 에서
# 본 set 의 항목을 제거. auto-injected 는 deepagents 가, explicit 는 executor
# 가 top-level 설정으로 처리하므로 build 시 중복 인스턴스화 방지가 목적.
DEEPAGENT_BUILTIN_TYPES: frozenset[str] = (
    DEEPAGENT_AUTO_INJECTED_TYPES | MOLDY_COMPAT_INJECTED_TYPES | EXPLICITLY_INSTANTIATED_TYPES
)


def is_superseded(middleware_type: str) -> bool:
    """A catalog type replaced by another feature (``pii`` → guardrails); not offered anew."""
    return bool(MIDDLEWARE_REGISTRY.get(middleware_type, {}).get("superseded_by"))


def is_disabled(middleware_type: str) -> bool:
    """A catalog type that never runs (host shells, host-disk search, unread entries)."""
    return bool(MIDDLEWARE_REGISTRY.get(middleware_type, {}).get("disabled_reason"))


def is_offered(middleware_type: str) -> bool:
    """A catalog type that may be added to an agent."""
    return (
        middleware_type in MIDDLEWARE_REGISTRY
        and not is_superseded(middleware_type)
        and not is_disabled(middleware_type)
    )


def newly_disabled_types(requested: Iterable[str], existing: Iterable[str] = ()) -> list[str]:
    """Disabled types in ``requested`` that ``existing`` did not already carry."""
    kept = set(existing)
    return sorted({t for t in requested if is_disabled(t) and t not in kept})


def reject_newly_disabled(requested: Iterable[str], existing: Iterable[str] = ()) -> None:
    """Refuse to add a disabled type; one an agent already carries may stay (it never runs)."""
    if disabled := newly_disabled_types(requested, existing):
        from app.exceptions import AppError

        raise AppError(
            code="middleware_disabled",
            message=f"이 미들웨어는 더 이상 추가할 수 없습니다: {', '.join(disabled)}",
            status=422,
        )


def without_disabled(configs: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """``configs`` minus disabled types, for copies (publish, install) that never run them."""
    return [config for config in configs if not is_disabled(str(config.get("type") or ""))]


def get_middleware_registry(*, exclude_builtin: bool = False) -> list[dict[str, Any]]:
    """Return the middleware catalog.

    Each entry includes type key plus all metadata (name, display_name,
    description, category, config_schema, provider_specific).

    Args:
        exclude_builtin: True이면 deepagents가 자동 추가하는 타입과 Moldy가
            build_agent()에서 호환 목적으로 직접 주입하는 타입을 카탈로그에서
            제외한다. ``human_in_the_loop`` 같이 사용자가 도구별 ``interrupt_on``
            정책을 정의해야 동작하는 explicit 타입은 노출된다 — executor 가
            사용자 설정을 읽어 top-level 정책으로 전달한다.
    """
    return [
        {"type": key, **entry}
        for key, entry in MIDDLEWARE_REGISTRY.items()
        if not exclude_builtin
        or key not in (DEEPAGENT_AUTO_INJECTED_TYPES | MOLDY_COMPAT_INJECTED_TYPES)
    ]
