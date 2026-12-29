"""What a failed run may tell people: text written for them, or a machine code.

The text of any other exception can carry internal addresses, identifiers or paths, so
it belongs in the server log only. Rows saved before this rule still hold such text;
:func:`stored_run_error_message` and :func:`stored_trigger_error` hide it when they are read.
"""

from __future__ import annotations

import re
from typing import Final

from app.exceptions import AppError

_PROVIDER_ERROR_MARKERS = (
    "Budget has been exceeded",
    "budget_exceeded",
    "Max budget",
    "Current cost",
    "Team=",
    "BadRequestError",
    "RateLimitError",
    "AuthenticationError",
    "PermissionDeniedError",
    "openai.",
    "anthropic",
    "google.api",
)
_PROVIDER_PACKAGES: Final = frozenset({"openai", "langchain_openai", "anthropic", "google"})

_SECRETISH_RE = re.compile(
    r"(?i)(api[_-]?key|access[_-]?token|refresh[_-]?token|secret|authorization|bearer)"
)

_DEFAULT_MODEL_ERROR_MESSAGE = (
    "모델 제공자 요청이 실패했습니다. 모델 설정, 자격증명, 사용량 한도를 확인해주세요."
)
_DEFAULT_ERROR_MESSAGE = "응답 생성 중 오류가 발생했습니다."
_CONNECTION_MESSAGES: Final = {
    "provider_timeout": "모델 서버가 제때 응답하지 않았습니다. 잠시 후 다시 시도해 주세요.",
    "provider_disconnected": "모델 서버와의 연결이 끊겼습니다. 잠시 후 다시 시도해 주세요.",
    "provider_failed": _DEFAULT_MODEL_ERROR_MESSAGE,
    "provider_temporarily_unavailable": (
        "일시적인 장애로 모델을 사용할 수 없습니다. 잠시 뒤 다시 시도해 주세요."
    ),
    "provider_rate_limited": ("모델에 보낸 요청이 너무 많습니다. 잠시 뒤 다시 시도해 주세요."),
    "provider_access_denied": ("이 모델을 사용할 권한이 없습니다. 모델 접근 권한을 확인해 주세요."),
    "provider_invalid_request": (
        "모델이 요청 형식을 지원하지 않습니다. 요청 내용과 모델 설정을 확인해 주세요."
    ),
    "llm_credential_required": "모델의 API 키를 사용할 수 없습니다. 키를 다시 연결해 주세요.",
    "provider_budget_exceeded": (
        "모델 제공사의 사용 한도에 도달했습니다. 관리자에게 한도를 확인해 주세요."
    ),
    "provider_insufficient_balance": (
        "모델 제공사 계정의 잔액이 부족합니다. 결제 설정을 확인해 주세요."
    ),
    "provider_model_retired": (
        "선택한 모델을 더 이상 사용할 수 없습니다. 다른 모델을 선택해 주세요."
    ),
    "provider_context_exceeded": (
        "모델이 한 번에 읽을 수 있는 분량을 넘었습니다. 요청을 나누거나 새 대화를 시작해 주세요."
    ),
    "external_service_timeout": (
        "외부 서비스가 제때 응답하지 않았습니다. 잠시 후 다시 시도해 주세요."
    ),
    "external_service_disconnected": (
        "외부 서비스와의 연결이 끊겼습니다. 연결 설정을 확인하고 잠시 후 다시 시도해 주세요."
    ),
    "external_service_failed": (
        "외부 서비스가 요청을 처리하지 못했습니다. "
        "도구 설정과 연결한 계정의 권한을 확인한 뒤 다시 시도해 주세요."
    ),
    "external_address_blocked": (
        "허용되지 않은 주소여서 요청을 보내지 않았습니다. "
        "도구나 연결에 설정한 주소와 허용된 주소를 확인해 주세요."
    ),
    "external_address_unknown": (
        "연결할 주소를 찾지 못했습니다. 도구나 연결에 설정한 주소가 맞는지 확인해 주세요."
    ),
}
_CALL_LIMIT_MESSAGE = (
    "에이전트에 정해 둔 호출 한도에 도달해 실행을 멈췄습니다. "
    "에이전트 설정에서 한도를 늘리거나 작업을 나눠서 요청해 주세요."
)

TRIGGER_RUN_FAILED: Final = "run_failed"
_CODE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}(:[A-Za-z0-9_]{1,64})?")
_REASON = re.compile(r"([a-z][a-z_]{0,63}): (.+)", re.DOTALL)
_HANGUL = re.compile(r"[가-힣]")
_RAW_MARK = re.compile(r"://|[{}]|Traceback")
_TRIGGER_TEXT_CODES: Final = {
    "trigger is not active": "trigger_inactive",
    "max_runs reached": "max_runs_reached",
    "end_at reached": "end_at_reached",
    "agent has no model bound": "agent_model_missing",
    "run canceled": "run_canceled",
    "긴급 중지된 에이전트는 실행할 수 없습니다": "agent_emergency_stopped",
}
_APPROVAL_END_CODES: Final = {
    "approval_expired": "approval_expired",
    "emergency_stop": "agent_emergency_stopped",
}


class PublicRunError(ValueError):
    """A run failure whose text is written for the person who started the run."""


def public_error_text(error: BaseException) -> str | None:
    """The text of ``error`` when it is meant for people or is a machine code."""
    from app.agent_runtime.moldy_budget import MainInputLimitExceeded, MainInputLimitMissing
    from app.agent_runtime.run_error_codes import CALL_LIMIT_ERRORS
    from app.agent_runtime.runtime.model_response_content import OutputLimitError
    from app.agent_runtime.runtime.repeated_steps import RepeatedStepsError
    from app.agent_runtime.stream_retry_policy import PartialModelStreamError
    from app.team.split_wait import TeamWaitSkippedError

    if isinstance(error, AppError):
        return error.message
    if isinstance(error, CALL_LIMIT_ERRORS):
        return _CALL_LIMIT_MESSAGE
    raw = str(error).strip()
    if isinstance(
        error,
        (
            PublicRunError,
            MainInputLimitExceeded,
            MainInputLimitMissing,
            OutputLimitError,
            PartialModelStreamError,
            RepeatedStepsError,
            TeamWaitSkippedError,
        ),
    ):
        return raw or None
    code = getattr(error, "code", None)
    if isinstance(code, str) and _CODE.fullmatch(raw) and code in (raw, raw.split(":")[0]):
        return raw
    return None


def audit_error_reason(error: BaseException) -> str:
    """What an audit row may say about a failed call: public text or a machine code."""
    from app.agent_runtime.run_error_codes import PROVIDER_FAILED, SERVICE_FAILED, run_error_code

    code = public_error_text(error) or run_error_code(error, TRIGGER_RUN_FAILED)
    status = getattr(getattr(error, "response", None), "status_code", None)
    if isinstance(status, int) and code in (PROVIDER_FAILED, SERVICE_FAILED, TRIGGER_RUN_FAILED):
        return f"http_{status}"
    return code


def _from_provider(error: BaseException, raw: str) -> bool:
    return (
        type(error).__module__.split(".")[0] in _PROVIDER_PACKAGES
        or _SECRETISH_RE.search(raw) is not None
        or any(marker in raw for marker in _PROVIDER_ERROR_MARKERS)
    )


def public_stream_error_message(error: Exception) -> str:
    from app.agent_runtime.run_error_codes import run_error_code

    text = public_error_text(error)
    if text is not None:
        return text
    if message := _CONNECTION_MESSAGES.get(run_error_code(error, "")):
        return message
    if _from_provider(error, str(error)):
        return _DEFAULT_MODEL_ERROR_MESSAGE
    return _DEFAULT_ERROR_MESSAGE


def written_for_people(text: str) -> bool:
    """Whether saved run text is a machine code or one of our Korean sentences."""
    return _CODE.fullmatch(text) is not None or (
        _HANGUL.search(text) is not None and _RAW_MARK.search(text) is None
    )


def stored_run_error_message(text: str | None) -> str | None:
    """A saved chat run's message as an API may return it."""
    if text is None or written_for_people(text):
        return text
    return _DEFAULT_ERROR_MESSAGE


def stored_trigger_error(text: str | None) -> str | None:
    """A saved schedule failure as a code: ``reason``, ``reason: code`` or ``run_failed``."""
    from app.authz.dispatch_block import BLOCK_REASONS

    if text is None or _CODE.fullmatch(text):
        return text
    if text in _TRIGGER_TEXT_CODES:
        return _TRIGGER_TEXT_CODES[text]
    if text.startswith("per_user "):
        return "agent_identity_error"
    if text.startswith("approval "):
        return _APPROVAL_END_CODES.get(text.removeprefix("approval "), "approval_canceled")
    blocked = _REASON.fullmatch(text)
    if blocked is not None and blocked[1] in BLOCK_REASONS:
        return text if _CODE.fullmatch(blocked[2]) else blocked[1]
    return TRIGGER_RUN_FAILED


__all__ = [
    "TRIGGER_RUN_FAILED",
    "PublicRunError",
    "audit_error_reason",
    "public_error_text",
    "public_stream_error_message",
    "stored_run_error_message",
    "stored_trigger_error",
    "written_for_people",
]
