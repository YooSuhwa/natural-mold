"""One table for run error codes of prepared-lease failures (parent Task 10, I24 M2).

Chat, Agent API and trigger entries all map a failure to the durable
``ConversationRun.error_code`` through this module, so the same denial never
surfaces as ``stream_error`` in one entry and ``runtime_error`` in another:

* a mid-run :class:`~app.agent_runtime.lease_dispatch_permit.DispatchDeniedError`
  (or any exception chained from one) whose ``code`` is in
  :data:`DENIAL_RUN_ERROR_CODES` maps to that table's run code;
* a pre-marker ``PreparedStartError`` (code :data:`PREPARED_START_FAILED`) maps
  to its ``__cause__``'s machine code, when that code is a plain identifier.

Linked envelopes inherit the mapped code (:func:`inherited_envelope_code`).
Only machine codes are returned, never exception text or physical paths.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain.agents.middleware.tool_call_limit import ToolCallLimitExceededError
from langgraph.errors import GraphRecursionError

from app.agent_runtime.runtime.model_refusal import RUN_ERROR_CODE as REFUSAL_RUN_ERROR_CODE
from app.agent_runtime.runtime.model_refusal import classify_refusal
from app.agent_runtime.runtime.model_response_content import OutputLimitError
from app.agent_runtime.runtime.repeated_steps import RepeatedStepsError
from app.agent_runtime.stream_retry_policy import PartialModelStreamError
from app.conversation_gate.decisions import GateRejected
from app.exceptions import ConflictError, RoomBudgetExceeded
from app.skills.execution.skill_errors import MESSAGES as SKILL_ERRORS

PREPARED_START_FAILED = "prepared_run_start_failed"
DENIAL_RUN_ERROR_CODES: Mapping[str, str] = {
    "tenant_suspended": "tenant_suspended",
    "forbidden": "forbidden",
    "organization_archived": "organization_archived",
    "prepared_run_lease_missing": "prepared_run_lease_missing",
    "auth_required": "auth_required",
    "quota_exceeded": "quota_exceeded",
}
CALL_LIMIT_REACHED = "call_limit_reached"
CALL_LIMIT_ERRORS = (
    ModelCallLimitExceededError,
    ToolCallLimitExceededError,
    GraphRecursionError,
)
PROVIDER_TIMEOUT = "provider_timeout"
PROVIDER_DISCONNECTED = "provider_disconnected"
PROVIDER_FAILED = "provider_failed"
PROVIDER_TEMPORARILY_UNAVAILABLE = "provider_temporarily_unavailable"
PROVIDER_RATE_LIMITED = "provider_rate_limited"
PROVIDER_ACCESS_DENIED = "provider_access_denied"
PROVIDER_INVALID_REQUEST = "provider_invalid_request"
PROVIDER_INSUFFICIENT_BALANCE = "provider_insufficient_balance"
PROVIDER_MODEL_RETIRED = "provider_model_retired"
PROVIDER_CONTEXT_EXCEEDED = "provider_context_exceeded"
SERVICE_TIMEOUT = "external_service_timeout"
SERVICE_DISCONNECTED = "external_service_disconnected"
SERVICE_FAILED = "external_service_failed"
ADDRESS_BLOCKED = "external_address_blocked"
ADDRESS_UNKNOWN = "external_address_unknown"
CONNECTION_RUN_CODES = frozenset(
    {
        PROVIDER_TIMEOUT,
        PROVIDER_DISCONNECTED,
        PROVIDER_FAILED,
        PROVIDER_TEMPORARILY_UNAVAILABLE,
        PROVIDER_RATE_LIMITED,
        PROVIDER_ACCESS_DENIED,
        PROVIDER_INVALID_REQUEST,
        PROVIDER_INSUFFICIENT_BALANCE,
        PROVIDER_MODEL_RETIRED,
        PROVIDER_CONTEXT_EXCEEDED,
        SERVICE_TIMEOUT,
        SERVICE_DISCONNECTED,
        SERVICE_FAILED,
        ADDRESS_BLOCKED,
        ADDRESS_UNKNOWN,
    }
)
_INHERITED = frozenset(DENIAL_RUN_ERROR_CODES.values())
_CODE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}(:[A-Za-z0-9_]{1,64})?")
_MODEL_SDK_MODULE = re.compile(
    r"(openai|anthropic|google\.genai|langchain_google_genai|langchain_openai)(\.|$)"
)
_MAX_CHAIN = 8
ROOM_BUDGET_RUN_CODES = frozenset(
    f"room_budget_{reason}"
    for reason in (
        "assignment_limit",
        "run_limit",
        "concurrent_runs",
        "elapsed",
        "auto_streak",
        "auto_spend",
        "request_spend",
        "room_spend",
        "unmeasured_spend",
        "unquoted_model",
    )
)

_PROTECTED_RUN_CODES = (
    frozenset(SKILL_ERRORS)
    | frozenset(DENIAL_RUN_ERROR_CODES.values())
    | {
        REFUSAL_RUN_ERROR_CODE,
        PartialModelStreamError.code,
        OutputLimitError.code,
        RepeatedStepsError.code,
        CALL_LIMIT_REACHED,
        "moldy_input_limit_missing",
        "moldy_input_limit_exceeded",
        "provider_budget_exceeded",
        "llm_credential_required",
        "team_wait_skipped",
        "recovery_output_started",
        "recovery_policy_changed",
        "recovery_checkpoint_unavailable",
        "recovery_steer_unconfirmed",
        "recovery_model_attempt_limit",
        "recovery_model_attempt_unproven",
        "recovery_tool_not_allowed",
        "recovery_effect_unconfirmed",
        "tool_call_in_progress",
        "tool_receipt_conflict",
        "tool_result_unavailable",
        "STALE_INTERRUPT",
    }
    | CONNECTION_RUN_CODES
    | ROOM_BUDGET_RUN_CODES
)


class _ProtectedStreamError(Exception):
    def __init__(self, code: str | None) -> None:
        super().__init__("응답 생성 중 오류가 발생했습니다.")
        self.code = code


def protected_stream_error(error: Exception) -> Exception:
    """Return a body-free failure for a protected run, without retaining its traceback."""
    for item in _chain(error):
        if isinstance(item, GateRejected):
            return GateRejected(item.reason)
    code = run_error_code(error, "")
    return _ProtectedStreamError(code if code in _PROTECTED_RUN_CODES else None)


def _code(error: BaseException) -> str | None:
    code = getattr(error, "code", None)
    return code if isinstance(code, str) else None


def _chain(error: BaseException | None) -> list[BaseException]:
    seen: list[BaseException] = []
    while error is not None and len(seen) < _MAX_CHAIN and error not in seen:
        seen.append(error)
        error = error.__cause__ or error.__context__
    return seen


def model_login_required(error: BaseException | None) -> bool:
    from openai import APIStatusError

    from app.llm_authz.contract import REASON, VERDICT, Refusal

    for item in _chain(error):
        if _MODEL_SDK_MODULE.match(type(item).__module__):
            headers = getattr(getattr(item, "response", None), "headers", None)
            if (
                headers
                and headers.get(VERDICT) == "denied"
                and headers.get(REASON) == Refusal.CREDENTIAL
            ):
                return True
        if _code(item) == "llm_credential_required" or (
            (
                isinstance(item, APIStatusError)
                or type(item).__module__.split(".")[0] in {"anthropic", "google"}
            )
            and (getattr(item, "status_code", None) == 401 or getattr(item, "code", None) == 401)
        ):
            return True
    return False


def denial_error_code(error: BaseException | None) -> str | None:
    """The run code for a dispatch denial anywhere in ``error``'s chain."""

    for item in _chain(error):
        code = _code(item)
        if code is not None and code in DENIAL_RUN_ERROR_CODES:
            return DENIAL_RUN_ERROR_CODES[code]
    return None


def prestart_error_code(error: BaseException | None) -> str | None:
    """The cause's machine code of a pre-marker ``PreparedStartError``."""

    if error is None or _code(error) != PREPARED_START_FAILED or error.__cause__ is None:
        return None
    code = _code(error.__cause__)
    return code if code is not None and _CODE.fullmatch(code) else None


def _raised_in_model_sdk(error: BaseException) -> bool:
    """The model SDKs pass on a raw transport error when a stream breaks while it is read."""
    trace = error.__traceback__
    while trace is not None:
        if _MODEL_SDK_MODULE.match(trace.tb_frame.f_globals.get("__name__", "")):
            return True
        trace = trace.tb_next
    return False


def connection_error_code(error: BaseException | None) -> str | None:
    """The code of a failed call to a model server or an external service."""
    import anthropic
    import httpx
    import httpx2
    import openai
    from langchain_anthropic import StreamChunkTimeoutError as AnthropicStreamTimeout
    from langchain_core.exceptions import ContextOverflowError
    from langchain_openai import StreamChunkTimeoutError as OpenAIStreamTimeout

    from app.llm_gateway.contracts import Failure, LLMErrorKind
    from app.llm_gateway.errors import RedactedSendError, classify
    from app.outbound.destination import OutboundBlockedError, OutboundResolveError

    causes: list[BaseException] = []
    while error is not None and len(causes) < _MAX_CHAIN and error not in causes:
        causes.append(error)
        error = error.__cause__
    for item in causes:
        if isinstance(item, OutboundResolveError):
            return ADDRESS_UNKNOWN
        if isinstance(item, OutboundBlockedError):
            return ADDRESS_BLOCKED
    for item in causes:
        if isinstance(
            item,
            (
                openai.APITimeoutError,
                anthropic.APITimeoutError,
                OpenAIStreamTimeout,
                AnthropicStreamTimeout,
            ),
        ):
            return PROVIDER_TIMEOUT
        if isinstance(item, (openai.APIConnectionError, anthropic.APIConnectionError)):
            return PROVIDER_DISCONNECTED
        if isinstance(item, ContextOverflowError):
            return PROVIDER_CONTEXT_EXCEEDED
        if _MODEL_SDK_MODULE.match(type(item).__module__) or (
            isinstance(item, RedactedSendError) and item.failure is not None
        ):
            if getattr(getattr(item, "request", None), "method", None) == "GET":
                return PROVIDER_FAILED
            verified = getattr(item, "_moldy_stream_failure", None)
            failure = verified if isinstance(verified, Failure) else classify(item)
            if failure.kind is LLMErrorKind.BAD_REQUEST and failure.status in (400, 413, 422):
                return PROVIDER_INVALID_REQUEST
            if failure.kind is LLMErrorKind.AUTH and (
                failure.status == 401 or model_login_required(item)
            ):
                return "llm_credential_required"
            return {
                LLMErrorKind.SERVER: PROVIDER_TEMPORARILY_UNAVAILABLE,
                LLMErrorKind.GATEWAY: PROVIDER_TEMPORARILY_UNAVAILABLE,
                LLMErrorKind.RATE_LIMIT: PROVIDER_RATE_LIMITED,
                LLMErrorKind.AUTH: PROVIDER_ACCESS_DENIED,
                LLMErrorKind.DENIED: PROVIDER_ACCESS_DENIED,
                LLMErrorKind.TIMEOUT: PROVIDER_TIMEOUT,
                LLMErrorKind.CONNECT: PROVIDER_DISCONNECTED,
                LLMErrorKind.QUOTA: PROVIDER_INSUFFICIENT_BALANCE,
                LLMErrorKind.MODEL_GONE: PROVIDER_MODEL_RETIRED,
                LLMErrorKind.CONTEXT: PROVIDER_CONTEXT_EXCEEDED,
            }.get(failure.kind, PROVIDER_FAILED)
        if isinstance(item, (httpx.TransportError, httpx2.TransportError)):
            late = isinstance(item, (httpx.TimeoutException, httpx2.TimeoutException))
            if _raised_in_model_sdk(item):
                return PROVIDER_TIMEOUT if late else PROVIDER_DISCONNECTED
            return SERVICE_TIMEOUT if late else SERVICE_DISCONNECTED
        if isinstance(item, (httpx.HTTPStatusError, httpx2.HTTPStatusError)):
            return SERVICE_FAILED
    return None


def run_error_code(error: BaseException | None, default: str) -> str:
    """Durable ``ConversationRun.error_code`` for a failed run."""

    from app.agent_runtime.moldy_budget import MainInputLimitExceeded, MainInputLimitMissing
    from app.agent_runtime.recovery_stream import RecoveryOutputStarted
    from app.chat_recovery.checkpoint_errors import RecoveryCheckpointBlocked
    from app.chat_recovery.identity import RecoveryPolicyChanged
    from app.chat_recovery.model_attempts import RecoveryModelAttemptBlocked
    from app.chat_recovery.receipts import ToolRecoveryBlocked
    from app.team.split_wait import TeamWaitSkippedError

    for item in _chain(error):
        if isinstance(item, ConflictError) and item.code == "STALE_INTERRUPT":
            return item.code
        if isinstance(item, RoomBudgetExceeded):
            budget_code = f"room_budget_{item.reason}"
            return budget_code if budget_code in ROOM_BUDGET_RUN_CODES else default
        if isinstance(item, GateRejected):
            return item.reason.value
        if isinstance(item, _ProtectedStreamError):
            return item.code or default
        if isinstance(item, RecoveryOutputStarted):
            return "recovery_output_started"
        if isinstance(
            item,
            (
                RecoveryPolicyChanged,
                RecoveryCheckpointBlocked,
                ToolRecoveryBlocked,
                RecoveryModelAttemptBlocked,
            ),
        ):
            return item.code
    denial = denial_error_code(error)
    if denial is not None:
        return denial
    if classify_refusal(error) is not None:
        return REFUSAL_RUN_ERROR_CODE
    for item in _chain(error):
        if isinstance(
            item,
            PartialModelStreamError | TeamWaitSkippedError | OutputLimitError | RepeatedStepsError,
        ):
            return item.code
        if isinstance(item, CALL_LIMIT_ERRORS):
            return CALL_LIMIT_REACHED
    from openai import APIStatusError

    from app.llm_gateway.errors import provider_budget_exceeded

    if model_login_required(error):
        return "llm_credential_required"
    for item in _chain(error):
        if isinstance(item, APIStatusError) and item.status_code == 504:
            return PROVIDER_TIMEOUT
    if error is not None and provider_budget_exceeded(error):
        return "provider_budget_exceeded"
    for item in _chain(error):
        if isinstance(item, MainInputLimitMissing):
            return "moldy_input_limit_missing"
        if isinstance(item, MainInputLimitExceeded):
            return "moldy_input_limit_exceeded"
    return connection_error_code(error) or prestart_error_code(error) or default


def inherited_envelope_code(run_error: str | None) -> str | None:
    """A linked API/trigger envelope inherits only the shared denial codes."""

    return run_error if run_error in _INHERITED else None


__all__ = [
    "CALL_LIMIT_ERRORS",
    "CALL_LIMIT_REACHED",
    "CONNECTION_RUN_CODES",
    "DENIAL_RUN_ERROR_CODES",
    "PREPARED_START_FAILED",
    "PROVIDER_FAILED",
    "SERVICE_FAILED",
    "connection_error_code",
    "denial_error_code",
    "inherited_envelope_code",
    "model_login_required",
    "prestart_error_code",
    "protected_stream_error",
    "run_error_code",
]
