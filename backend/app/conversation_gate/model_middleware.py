"""Gate the ordinary chat model call at the installed Deep Agents middleware slots."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from typing import Any, cast

from deepagents.middleware.summarization import SummarizationState
from langchain.agents.middleware import AgentMiddleware, ModelRefusalMiddleware
from langchain.agents.middleware.types import ExtendedModelResponse, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, SystemMessage
from langchain_core.runnables.config import ensure_config, var_child_runnable_config

from app.agent_runtime.runtime.model_refusal import raise_if_filtered
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.history_messages import safe_history_message, tool_history_text
from app.conversation_gate.model_messages import message_text, safe_message
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.runtime_ids import new_model_call_id
from app.guardrails.history import current_inputs, model_copy
from app.guardrails.middleware import SUMMARIZATION_MIDDLEWARE_NAME, Guard, middleware_name
from app.guardrails.rules import Stage

# The public build_agent signature is shared by older callers and the executor facade.
# Only synchronous chat graph assembly sees this pin; the graph then owns its middleware.
_build_policy: ContextVar[GatePolicy | None] = ContextVar(
    "conversation_gate_model_build", default=None
)


@contextmanager
def chat_model_build(policy: GatePolicy | None) -> Iterator[None]:
    token = _build_policy.set(policy)
    try:
        yield
    finally:
        _build_policy.reset(token)


def current_model_build_policy() -> GatePolicy | None:
    return _build_policy.get()


def irreversible_guard(guard: Guard) -> Guard:
    """An original-free turn cannot store or reload a reversibly encrypted pseudonym map."""
    rules = tuple(
        replace(rule, action="redact") if rule.action == "pseudonymize" else rule
        for rule in guard.rules.rules
    )
    run_guard = Guard(
        replace(guard.rules, rules=rules),
        guard.tenant_id,
        guard.scope,
        interactive=guard.interactive,
    )
    run_guard.pseudonyms.scope = None
    return run_guard


async def _check_blocks(guard: Guard | None, texts: list[str], stage: Stage) -> None:
    # A redact action must never consume evidence of an existing stronger block. This
    # checker contains only block rules; it cannot produce pseudonyms or store originals.
    if guard is None or not texts or not guard.rules.packs_for(stage):
        return
    if any(result.blocked for result in await guard.check(texts, stage, record=False)):
        raise GateRejected(GateReason.POLICY_BLOCKED)


async def _request(policy: GatePolicy, request: ModelRequest, blocks: Guard | None) -> ModelRequest:
    if request.response_format is not None:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    try:
        readable = model_copy(request.messages)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    await _check_blocks(blocks, [message_text(m) for _, m in current_inputs(readable)], "input")
    texts = [tool_history_text(m) for m in readable]
    if request.system_message:
        texts.append(message_text(request.system_message))
    await _check_blocks(blocks, texts, "llm_send")
    messages = [
        await safe_history_message(policy, message, direction="ingress") for message in readable
    ]
    system = request.system_message
    if system is not None:
        system = cast(SystemMessage, await safe_message(policy, system, direction="ingress"))
    return request.override(messages=messages, system_message=system, tools=[], tool_choice=None)


async def _response(
    policy: GatePolicy, response: ModelResponse, blocks: Guard | None, *, server_metadata: bool
) -> ModelResponse:
    if response.structured_response is not None or len(response.result) != 1:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    reply = response.result[0]
    if not isinstance(reply, AIMessage):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    await _check_blocks(blocks, [message_text(reply)], "output")
    return ModelResponse(
        result=[
            await safe_message(policy, reply, direction="egress", server_metadata=server_metadata)
        ]
    )


class _TextHistory(AgentMiddleware):
    # The installed summarizer can independently call a provider and offload its answer to
    # an archive. Ordinary text turns consume the inspected history directly on this path.
    state_schema = SummarizationState

    def __init__(self, policy: GatePolicy, blocks: Guard | None) -> None:
        self.policy = policy
        self.blocks = blocks

    @property
    def name(self) -> str:
        return SUMMARIZATION_MIDDLEWARE_NAME

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        # Apply legacy refusal records before removing nonpublic provider metadata. Guardrail
        # actions and memory injection inside this slot still run on the inspected copy.
        response = await handler(await _request(self.policy, request, self.blocks))
        if isinstance(response, ExtendedModelResponse):
            # The ordinary text surface carries no arbitrary Command state updates.
            if response.command is not None:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            response = response.model_response
        if not isinstance(response, ModelResponse):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        # Legacy pseudonym restoration and fallback middleware may modify the inner reply.
        return await _response(self.policy, response, self.blocks, server_metadata=True)

    def wrap_tool_call(self, request: Any, handler: Any) -> Any:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)


class _TextProvider(ModelRefusalMiddleware):
    """Deep Agents puts the refusal slot inside prompt caching, skills and memory injection."""

    def __init__(self, policy: GatePolicy, blocks: Guard | None) -> None:
        self.policy = policy
        self.blocks = blocks

    @property
    def name(self) -> str:
        return "ModelRefusalMiddleware"

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]
    ) -> ModelResponse:
        # Additional provider fields can carry arbitrary text, e.g. stop or prediction.
        # Only numeric generation parameters are defined for this text surface.
        if any(
            k not in ("temperature", "top_p", "max_tokens", "max_completion_tokens", "seed")
            or type(v) not in (int, float)
            for k, v in request.model_settings.items()
        ):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        checked = await _request(self.policy, request, self.blocks)
        # LangChain uses this invocation identity when the provider does not supply its own.
        config = ensure_config()
        config["run_id"] = new_model_call_id()
        token = var_child_runnable_config.set(config)
        try:
            response = raise_if_filtered(await super().awrap_model_call(checked, handler))
        finally:
            var_child_runnable_config.reset(token)
        return await _response(self.policy, response, self.blocks, server_metadata=False)


def text_model_stack(
    middleware: Sequence[Any], policy: GatePolicy, guard: Guard | None
) -> list[Any]:
    blocks = None
    if guard is not None:
        rules = tuple(rule for rule in guard.rules.rules if rule.action == "block")
        if rules:
            blocks = Guard(replace(guard.rules, rules=rules), guard.tenant_id)
    return [
        *(item for item in middleware if middleware_name(item) != SUMMARIZATION_MIDDLEWARE_NAME),
        _TextHistory(policy, blocks),
        _TextProvider(policy, blocks),
    ]
