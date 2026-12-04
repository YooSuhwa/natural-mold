"""Middleware registry for AI agent middleware configuration.

Defines 22 middleware types that can be attached to agents.
Actual langchain.agents.middleware imports are deferred — if the package
is not yet installed, build_middleware_instances() returns an empty list.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator
from typing import Any, Literal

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
        "config_schema": {
            "token_count_method": {
                "type": "string",
                "enum": ["approximate", "model"],
                "description": "토큰을 세는 방식 (approximate | model)",
            },
        },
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
                "type": "interrupt_on",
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
                "enum": ["email", "credit_card", "ip", "mac_address", "url"],
                "description": "감지할 PII 종류 (email | credit_card | ip | mac_address | url)",
            },
            "strategy": {
                "type": "string",
                "default": "redact",
                "enum": ["block", "redact", "mask", "hash"],
                "description": "감지 시 처리 방식 (block | redact | mask | hash)",
            },
            "apply_to_input": {"type": "boolean", "description": "사용자 입력 검사"},
            "apply_to_output": {"type": "boolean", "description": "모델 응답 검사"},
            "apply_to_tool_results": {"type": "boolean", "description": "도구 결과 검사"},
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
        "config_schema": {
            "max_tools": {
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
                "description": "선택할 최대 도구 수",
            },
            "always_include": {
                "type": "string_list",
                "description": "항상 포함할 도구 이름",
            },
            "on_parsing_failure": {
                "type": "parsing_failure",
                "description": "선택 응답을 읽지 못했을 때 (error | none | all | 도구 이름 목록)",
            },
            "max_retries": {
                "type": "integer",
                "minimum": 0,
                "maximum": 5,
                "description": "선택 응답을 다시 받는 횟수",
            },
            "system_prompt": {
                "type": "string",
                "max_length": 4000,
                "description": "도구 선택 지시문",
            },
            "model": {
                "type": "model",
                "description": "도구 선택에 쓸 모델 (provider:model, 비우면 에이전트 모델)",
            },
        },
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
                "minimum": 0,
                "description": "스레드당 최대 모델 호출 횟수",
            },
            "run_limit": {
                "type": "integer",
                "default": 5,
                "minimum": 0,
                "description": "실행당 최대 모델 호출 횟수",
            },
            "exit_behavior": {
                "type": "string",
                "default": "end",
                "enum": ["end", "error"],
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
                "minimum": 0,
                "maximum": 10,
                "description": "최대 재시도 횟수",
            },
            "tools": {
                "type": "string_list",
                "description": "재시도할 도구 이름 (비우면 모든 도구)",
            },
            "backoff_factor": {
                "type": "number",
                "minimum": 0,
                "maximum": 10,
                "description": "재시도 간격 증가 배수",
            },
            "initial_delay": {
                "type": "number",
                "minimum": 0,
                "maximum": 60,
                "description": "첫 재시도까지 대기 시간(초)",
            },
            "max_delay": {
                "type": "number",
                "minimum": 0,
                "maximum": 600,
                "description": "재시도 대기 시간 상한(초)",
            },
            "jitter": {"type": "boolean", "description": "대기 시간에 무작위 변동 추가"},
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
                "minimum": 0,
                "description": "실행당 최대 도구 호출 횟수 (0이면 호출 금지)",
            },
            "thread_limit": {
                "type": "integer",
                "minimum": 0,
                "description": "대화 전체의 최대 도구 호출 횟수",
            },
            "tool_name": {
                "type": "string",
                "max_length": 128,
                "description": "이 도구에만 제한을 적용 (비우면 모든 도구)",
            },
            "exit_behavior": {
                "type": "string",
                "default": "continue",
                "enum": ["continue", "end", "error"],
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
                "minimum": 0,
                "maximum": 10,
                "description": "최대 재시도 횟수",
            },
            "backoff_factor": {
                "type": "number",
                "minimum": 0,
                "maximum": 10,
                "description": "재시도 간격 증가 배수",
            },
            "initial_delay": {
                "type": "number",
                "minimum": 0,
                "maximum": 60,
                "description": "첫 재시도까지 대기 시간(초)",
            },
            "max_delay": {
                "type": "number",
                "minimum": 0,
                "maximum": 600,
                "description": "재시도 대기 시간 상한(초)",
            },
            "jitter": {"type": "boolean", "description": "대기 시간에 무작위 변동 추가"},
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
        "config_schema": {
            "model": {
                "type": "string",
                "pattern": r"^[a-z0-9][a-z0-9.-]{0,63}$",
                "description": "모더레이션 모델 (예: omni-moderation-latest)",
            },
            "check_input": {"type": "boolean", "description": "사용자 입력 검사"},
            "check_output": {"type": "boolean", "description": "모델 응답 검사"},
            "check_tool_results": {"type": "boolean", "description": "도구 결과 검사"},
            "exit_behavior": {
                "type": "string",
                "enum": ["error", "end", "replace"],
                "description": "문제가 발견됐을 때 동작 (error | end | replace)",
            },
            "violation_message": {
                "type": "violation_template",
                "max_length": 500,
                "description": "문제가 발견됐을 때 보여 줄 문구 ({categories} 등 사용 가능)",
            },
        },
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

        invalid = middleware_param_errors(middleware_type, params, resolved=True)
        if invalid:
            # Names only: a stored value may carry a secret.
            logger.warning(
                "Middleware '%s' ignores invalid params: %s", middleware_type, sorted(invalid)
            )
        params = valid_middleware_params(middleware_type, params, resolved=True)
        coerced = _coerce_tuple_params(params, registry_entry.get("config_schema", {}))
        if middleware_type == "tool_call_limit":
            if "limit" in coerced:
                # Stored before run_limit: the old single limit counted calls per run.
                legacy_limit = coerced.pop("limit")
                coerced.setdefault("run_limit", legacy_limit)
            if "thread_limit" in coerced:
                # A thread-only limit stays one: the default run_limit could exceed it.
                # A run limit above it was dropped as invalid: the thread limit still caps.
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
            from app.agent_runtime.stream_retry_policy import room_dispatch_denied

            def _retry_unless_refused(exc: Exception) -> bool:
                return not (
                    room_dispatch_denied(exc)
                    or resending_refused_request.get()
                    or classify_refusal(exc) is not None
                )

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

# The runtime installs its own: the settings catalog hides them and nothing offers them.
_HIDDEN_FROM_CATALOG: frozenset[str] = DEEPAGENT_AUTO_INJECTED_TYPES | MOLDY_COMPAT_INJECTED_TYPES


def is_superseded(middleware_type: str) -> bool:
    """A catalog type replaced by another feature (``pii`` → guardrails); not offered anew."""
    return bool(MIDDLEWARE_REGISTRY.get(middleware_type, {}).get("superseded_by"))


def is_disabled(middleware_type: str) -> bool:
    """A catalog type that never runs (host shells, host-disk search, unread entries)."""
    return bool(MIDDLEWARE_REGISTRY.get(middleware_type, {}).get("disabled_reason"))


def is_offered(middleware_type: str) -> bool:
    """A type that may be added to an agent: what the settings picker shows.

    The builder and the assistant add only these. A type the runtime installs itself is
    hidden from the settings screen and left out of the run, so an added one would be
    invisible and do nothing.
    """
    return (
        middleware_type in MIDDLEWARE_REGISTRY
        and middleware_type not in _HIDDEN_FROM_CATALOG
        and not is_superseded(middleware_type)
        and not is_disabled(middleware_type)
    )


def never_runs(middleware_type: str) -> bool:
    """A stored type the run goes on without: unknown, or disabled.

    It installs nothing, so it must not change what a run may do (the lease, background
    targets, recovery, a model its params name).
    """
    return middleware_type not in MIDDLEWARE_REGISTRY or is_disabled(middleware_type)


def middleware_model_providers(middleware_type: str, params: Any) -> Iterator[str]:
    schema = MIDDLEWARE_REGISTRY[middleware_type].get("config_schema", {})
    for key, spec in schema.items():
        value = params.get(key) if isinstance(params, dict) else None
        if spec.get("type") == "model" and isinstance(value, str) and ":" in value:
            yield value.split(":", 1)[0]


def run_blocker(
    middleware_type: str, provider: str | None, params: Any = None
) -> Literal["skipped", "fails"] | None:
    """Why a configured middleware does not run as stored, for the run and its readiness.

    ``skipped``: the run goes on without it (unknown or disabled type). ``fails``: preparing
    the run raises: OpenAI moderation needs the agent's own OpenAI model route, and a
    middleware ``provider:model`` gets only the agent's own provider key.
    """
    if never_runs(middleware_type):
        return "skipped"
    if middleware_type == "openai_moderation" and provider != "openai":
        return "fails"
    if any(route != provider for route in middleware_model_providers(middleware_type, params)):
        return "fails"
    return None


def reject_unknown_types(requested: Iterable[str], existing: Iterable[str] = ()) -> None:
    """Refuse a type the catalog does not have; one an agent already carries may stay.

    The settings screen sends stored entries back, so refusing a stored one would stop the
    agent from being saved at all (it never runs).
    """
    kept = set(existing)
    if unknown := sorted({t for t in requested if t not in MIDDLEWARE_REGISTRY and t not in kept}):
        from app.exceptions import AppError

        raise AppError(
            code="middleware_unknown",
            message=f"알 수 없는 미들웨어는 추가할 수 없습니다: {', '.join(unknown)}",
            status=422,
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


# ---------------------------------------------------------------------------
# Stored params: ``config_schema`` is the whole contract
# ---------------------------------------------------------------------------

# Accepted when stored before the schema changed; build maps them (tool_call_limit).
_LEGACY_PARAMS: dict[str, dict[str, dict[str, Any]]] = {
    "tool_call_limit": {"limit": {"type": "integer", "minimum": 0}},
}
# Honoured at run time exactly as stored before the schema, never accepted on a new or
# changed entry: a custom PII type with its own detector regex (the old PII middleware;
# guardrails replace it for new rules).
_RUNTIME_ONLY_PARAMS: dict[str, dict[str, dict[str, Any]]] = {
    "pii": {
        "pii_type": {"type": "string", "pattern": r"^[a-z][a-z0-9_]{0,63}$"},
        "detector": {"type": "regex", "max_length": 1000},
    },
}
# Set by the runtime right before the build, never stored (``runtime.models``).
_RUNTIME_INJECTED: dict[str, frozenset[str]] = {
    "openai_moderation": frozenset({"client", "async_client"}),
}
_DECISIONS = frozenset({"approve", "edit", "reject", "respond"})
_TUPLE_UNITS = frozenset({"tokens", "messages", "fraction"})
_PARSING_FAILURE = frozenset({"error", "none", "all"})
_VIOLATION_FIELDS = frozenset({"categories", "category_scores", "original_content"})
_MAX_LIST_ITEMS = 100
_MAX_NAME_LENGTH = 200


def _interrupt_on_error(value: Any) -> str | None:
    if not isinstance(value, dict):
        return "도구 이름별 설정이어야 합니다"
    for tool_name, entry in value.items():
        if not isinstance(tool_name, str) or not tool_name or len(tool_name) > _MAX_NAME_LENGTH:
            return "도구 이름이 올바르지 않습니다"
        if isinstance(entry, bool):
            continue
        if not isinstance(entry, dict) or set(entry) - {"allowed_decisions", "description"}:
            return f"'{tool_name}'에는 true/false 또는 allowed_decisions·description만 씁니다"
        decisions = entry.get("allowed_decisions", [])
        if (
            not isinstance(decisions, list)
            or not all(isinstance(decision, str) for decision in decisions)
            or not set(decisions) <= _DECISIONS
        ):
            return (
                f"'{tool_name}'의 allowed_decisions는 approve·edit·reject·respond 중에서 고릅니다"
            )
        if not isinstance(entry.get("description", ""), str):
            return f"'{tool_name}'의 description은 문자열이어야 합니다"
    return None


def _number_error(spec: dict[str, Any], value: Any, *, integer: bool) -> str | None:
    allowed = (int,) if integer else (int, float)
    if not isinstance(value, allowed) or isinstance(value, bool):
        return "정수여야 합니다" if integer else "숫자여야 합니다"
    if "minimum" in spec and value < spec["minimum"]:
        return f"{spec['minimum']} 이상이어야 합니다"
    if "maximum" in spec and value > spec["maximum"]:
        return f"{spec['maximum']} 이하여야 합니다"
    return None


def _string_list_error(value: Any) -> str | None:
    if (
        not isinstance(value, list)
        or len(value) > _MAX_LIST_ITEMS
        or not all(isinstance(item, str) and 0 < len(item) <= _MAX_NAME_LENGTH for item in value)
    ):
        return f"문자열 목록이어야 합니다 (최대 {_MAX_LIST_ITEMS}개)"
    return None


def _violation_template_error(value: str) -> str | None:
    """Only the moderation fields, without format specs: ``{x:>2000000000}`` would expand."""
    from string import Formatter

    try:
        fields = list(Formatter().parse(value))
    except ValueError:
        return "중괄호 짝이 맞지 않습니다"
    for _text, field, spec, conversion in fields:
        if field is None:
            continue
        if field not in _VIOLATION_FIELDS or spec or conversion:
            return "{categories}·{category_scores}·{original_content}만 쓸 수 있습니다"
    return None


def _param_value_error(spec: dict[str, Any], value: Any, *, resolved: bool) -> str | None:
    import re

    kind = spec.get("type")
    if kind in ("integer", "number"):
        return _number_error(spec, value, integer=kind == "integer")
    if kind == "boolean":
        return None if isinstance(value, bool) else "true 또는 false여야 합니다"
    if kind in ("string", "regex", "violation_template"):
        if not isinstance(value, str):
            return "문자열이어야 합니다"
        if "enum" in spec and value not in spec["enum"]:
            return f"{', '.join(spec['enum'])} 중 하나여야 합니다"
        if len(value) > spec.get("max_length", _MAX_NAME_LENGTH):
            return "너무 깁니다"
        if "pattern" in spec and not re.fullmatch(spec["pattern"], value):
            return "형식이 올바르지 않습니다"
        if kind == "regex":
            re.compile(value)  # an invalid pattern raises re.error (a ValueError)
        if kind == "violation_template":
            return _violation_template_error(value)
        return None
    if kind == "string_list":
        return _string_list_error(value)
    if kind == "parsing_failure":
        if isinstance(value, str):
            return None if value in _PARSING_FAILURE else "error·none·all 또는 도구 이름 목록입니다"
        return _string_list_error(value)
    if kind == "model":
        if resolved:
            # The runtime resolves ``provider:model`` with the user's own key first; any
            # other value would reach LangChain's environment-key default.
            from langchain_core.language_models import BaseChatModel

            return None if isinstance(value, BaseChatModel) else "provider:model 형식이어야 합니다"
        provider, _, name = value.partition(":") if isinstance(value, str) else ("", "", "")
        return None if provider and name else "provider:model 형식이어야 합니다"
    if kind == "tuple":
        if (
            not isinstance(value, (list, tuple))
            or len(value) != 2
            or not isinstance(value[0], str)
            or value[0] not in _TUPLE_UNITS
            or not isinstance(value[1], (int, float))
            or isinstance(value[1], bool)
        ):
            return "[tokens|messages|fraction, 숫자] 형식이어야 합니다"
        return None
    if kind == "interrupt_on":
        return _interrupt_on_error(value)
    return "저장할 수 없는 설정입니다"


def _cross_field_errors(middleware_type: str, params: dict[str, Any]) -> dict[str, str]:
    """Combinations the constructor refuses, which would otherwise drop the whole limit."""
    if middleware_type != "tool_call_limit":
        return {}
    run_limit = params.get("run_limit", params.get("limit"))
    thread_limit = params.get("thread_limit")
    if (
        isinstance(run_limit, int)
        and isinstance(thread_limit, int)
        and not isinstance(run_limit, bool)
        and not isinstance(thread_limit, bool)
        and run_limit > thread_limit
    ):
        return {"run_limit": "thread_limit 이하여야 합니다"}
    return {}


def middleware_param_errors(
    middleware_type: str, params: Any, *, resolved: bool = False
) -> dict[str, str]:
    """Problems with ``params`` per key; empty when every key is declared and valid.

    ``resolved`` is the run-time view: ``provider:model`` strings became models, the
    runtime's own clients are set, and values stored before the schema are honoured.
    """
    if not isinstance(params, dict):
        return {"params": "설정 객체여야 합니다"}
    specs = {
        **MIDDLEWARE_REGISTRY.get(middleware_type, {}).get("config_schema", {}),
        **_LEGACY_PARAMS.get(middleware_type, {}),
        **(_RUNTIME_ONLY_PARAMS.get(middleware_type, {}) if resolved else {}),
    }
    injected = _RUNTIME_INJECTED.get(middleware_type, frozenset()) if resolved else frozenset()
    errors: dict[str, str] = {}
    for key, value in params.items():
        if key in injected:
            continue
        spec = specs.get(key)
        if spec is None:
            errors[str(key)] = "이 미들웨어에 없는 설정입니다"
            continue
        try:
            problem = _param_value_error(spec, value, resolved=resolved)
        except (TypeError, ValueError):  # unhashable or malformed nested values
            problem = "형식이 올바르지 않습니다"
        if problem is not None:
            errors[str(key)] = problem
    if not errors:
        errors = _cross_field_errors(middleware_type, params)
    return errors


def valid_middleware_params(
    middleware_type: str, params: Any, *, resolved: bool = False
) -> dict[str, Any]:
    """``params`` without the keys ``middleware_param_errors`` names."""
    if not isinstance(params, dict):
        return {}
    errors = middleware_param_errors(middleware_type, params, resolved=resolved)
    return {key: value for key, value in params.items() if key not in errors}


def param_change_errors(
    middleware_type: str, stored: Any, incoming: dict[str, Any]
) -> dict[str, str]:
    """Problems with changing ``incoming`` keys of a stored entry (assistant tool).

    Stored keys from before the schema stay as they are (the run handles them); only the
    keys being changed, and the merged combination, are checked.
    """
    errors = middleware_param_errors(middleware_type, incoming)
    if errors:
        return errors
    merged = {**(stored if isinstance(stored, dict) else {}), **incoming}
    return _cross_field_errors(middleware_type, merged)


def portable_middleware_configs(configs: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Configs a package carries and an install keeps: no type that never runs, valid params.

    An agent may keep an unknown stored type (saves send it back), but every agent made
    from a package that carries one is refused (``unknown middleware keys``).
    """
    return [
        {**config, "params": valid_middleware_params(str(config["type"]), config.get("params"))}
        for config in configs
        if not never_runs(str(config.get("type") or ""))
    ]


def reject_invalid_params(
    requested: Iterable[tuple[str, Any]], existing: Iterable[tuple[str, Any]] = ()
) -> None:
    """Refuse invalid params on entries that are new or changed (``existing`` may stay).

    An agent saved before the schema existed keeps saving unchanged entries; the run drops
    their invalid keys (``build_middleware_instances``). Entries compare by value, so a
    stored ``2.0`` that a browser sends back as ``2`` is still unchanged.
    """
    kept = list(existing)
    problems = [
        f"{middleware_type}.{name}: {problem}"
        for middleware_type, params in requested
        if not any(middleware_type == t and params == p for t, p in kept)
        for name, problem in middleware_param_errors(middleware_type, params).items()
    ]
    if problems:
        from app.exceptions import AppError

        raise AppError(
            code="middleware_params_invalid",
            message="미들웨어 설정을 저장할 수 없습니다: " + "; ".join(problems),
            status=422,
        )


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
        if not exclude_builtin or key not in _HIDDEN_FROM_CATALOG
    ]
