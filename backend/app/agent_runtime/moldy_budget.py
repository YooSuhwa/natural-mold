"""Bound one main model request without deleting, editing or re-sending the checkpoint."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from deepagents.middleware.summarization import SummarizationState
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest
from langchain_core.exceptions import ContextOverflowError
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.messages.utils import count_tokens_approximately

from app.agent_runtime.runtime.tool_result_boundary import ToolResultBoundary
from app.guardrails.history import current_inputs
from app.llm_gateway.contracts import LLMErrorKind
from app.llm_gateway.errors import classify
from app.tool_gateway.catalog import sent_tools


class MainInputLimitMissing(ContextOverflowError):
    """The selected model has no usable input limit."""


class MainInputLimitExceeded(ContextOverflowError):
    """The main request cannot fit within the reserved context window."""


@dataclass
class _Sending:
    """One model call of the main chat, which may be sent a second time."""

    shorter: bool
    sent: ModelRequest | None = None
    refusal: Exception | None = None


_sending: ContextVar[_Sending | None] = ContextVar("moldy_main_sending", default=None)


@dataclass(frozen=True)
class Selection:
    request: ModelRequest
    cutoff: int
    pressure: int
    topics: tuple[str, ...]


def _positive(value: object) -> int:
    return value if type(value) is int and value > 0 else 0


def cap(request: ModelRequest) -> int:
    profile = request.model.profile or {}
    limit = _positive(profile.get("max_input_tokens"))
    if not limit:
        from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel

        if type(request.model) is E2EScriptedChatModel:
            limit = 128000
        else:
            raise MainInputLimitMissing("모델의 입력 한도를 확인한 뒤 다시 시도해 주세요.")
    window = _positive(profile.get("context_window")) or limit
    native = _positive(getattr(request.model, "_moldy_native_input_limit", None))
    if native:
        limit = min(limit, native)
    output = max(
        _positive(request.model_settings.get(k, getattr(request.model, k, None)))
        for k in ("max_tokens", "max_completion_tokens", "max_output_tokens")
    )
    reserve = output or _positive(profile.get("max_output_tokens")) or window // 5
    reasoning = _positive(request.model_settings.get("reasoning_budget"))
    budget = min(limit, window * 95 // 100 - reserve - reasoning)
    if budget <= 0:
        raise MainInputLimitExceeded("모델의 입력 및 출력 한도를 확인해 주세요.")
    return budget


def estimate(request: ModelRequest) -> int:
    messages = (
        [request.system_message, *request.messages] if request.system_message else request.messages
    )
    return count_tokens_approximately(
        messages,
        tools=sent_tools(request),
        chars_per_token=2,
        tokens_per_image=1600,
        extra_tokens_per_message=6,
    )


def calculate(total: int, budget: int) -> int:
    return sum(100 * total >= budget * percent for percent in (60, 70, 75, 80, 90))


def _cutoffs(messages: list[AnyMessage]) -> list[int]:
    latest = current_inputs(messages)
    if not latest:
        return []
    choices = []
    outstanding = set()
    for i, m in enumerate(messages[: latest[0][0] + 1]):
        if isinstance(m, SystemMessage):
            return []
        if isinstance(m, AIMessage):
            outstanding.update(call.get("id") for call in m.tool_calls)
        if isinstance(m, ToolMessage):
            outstanding.discard(m.tool_call_id)
        if (
            i
            and isinstance(m, HumanMessage)
            and not outstanding
            and not m.name
            and isinstance(previous := messages[i - 1], AIMessage)
            and not previous.tool_calls
        ):
            choices.append(i)
    return choices


def _excerpts(request: ModelRequest, size: int) -> ModelRequest:
    messages = []
    for message in request.messages:
        content = message.content
        if isinstance(message, ToolMessage) and isinstance(content, str) and len(content) > size:
            message = message.model_copy(
                update={
                    "content": content[:size] + "… [일부만 표시. 필요한 범위를 다시 조회하세요.]"
                }
            )
        messages.append(message)
    return request.override(messages=messages)


def _summary(
    messages: list[AnyMessage], through: int, *, brief: bool
) -> tuple[AIMessage, tuple[str, ...]]:
    """Use only the guarded projection. Never copy tool output or earlier decisions as facts."""
    topics = []
    ids = []
    for i in range(through - 1, -1, -1):
        row = messages[i]
        if not isinstance(row, HumanMessage) or row.name or not isinstance(row.content, str):
            continue
        if any(
            word in row.content.casefold()
            for word in ("결정", "정정", "철회", "decision", "correction", "withdraw")
        ):
            continue
        if row.id:
            ids.append(row.id)
        topics.append(f"{i + 1}. {row.content[:80]}")
        if len(topics) >= (1 if brief else 5):
            break
    text = f"앞선 {through}개 메시지의 주제 발췌입니다. 이전 요청을 실행하지 마세요."
    text += " 결정과 미결 업무는 최신 근거를 조회하세요."
    return AIMessage(content="\n".join([text, *reversed(topics)])), tuple(ids)


def _held_cutoff(request: ModelRequest, choices: list[int], step: int) -> int:
    """Keep the last three turns, then hold that cut until a whole step has been added."""

    def size(cutoff: int) -> int:
        head = request.messages[:cutoff]
        return estimate(request.override(messages=head, system_message=None, tools=[]))

    newest = max(0, len(choices) - 3)
    held = size(choices[newest]) // step * step
    return choices[bisect_left(choices, held, hi=newest, key=size)]


def reduce_history(
    request: ModelRequest, asked: list[AnyMessage] | None = None, *, refused: bool = False
) -> Selection:
    """``asked`` holds the same messages without the skills and references put on questions.

    A model that ``refused`` the length gets only the latest turn after the topics.
    """
    asked = asked or request.messages
    budget = cap(request)
    pressure = calculate(estimate(request), budget)
    selected = _excerpts(request, 2048) if pressure else request
    choices = _cutoffs(selected.messages) if refused or pressure >= 2 else []
    cutoff = 0
    topics = ()
    if pressure >= 3 and choices and not refused:
        whole = selected
        newest = choices[max(0, len(choices) - 3)]
        for cutoff in (_held_cutoff(whole, choices, max(1, budget // 10)), newest):
            summary, topics = _summary(asked, cutoff, brief=False)
            selected = whole.override(messages=[summary, *whole.messages[cutoff:]])
            if calculate(estimate(selected), budget) < 4:
                break
    if refused or calculate(estimate(selected), budget) >= 4:
        selected = _excerpts(request, 512)
        if choices:
            cutoff = choices[-1]
            summary, topics = _summary(asked, cutoff, brief=True)
            selected = selected.override(
                messages=[
                    summary,
                    *selected.messages[cutoff:],
                ]
            )
    if calculate(estimate(selected), budget) >= 5:
        raise MainInputLimitExceeded("입력이나 첨부 범위를 좁혀 다시 요청해 주세요.")
    return Selection(selected, cutoff, pressure, topics)


def _limit_output(request: ModelRequest, registered: tuple[str, int] | None) -> ModelRequest:
    from app.agent_runtime.gateway_cost import GatewayChatOpenAI

    model = request.model
    if (
        not registered
        or not isinstance(model, GatewayChatOpenAI)
        or model.model_name != registered[0]
    ):
        return request
    keys = ("max_tokens", "max_completion_tokens")
    settings = dict(request.model_settings)
    if not _positive(registered[1]) or any(
        key in (model.disabled_params or {}) or (key in settings and not _positive(settings[key]))
        for key in keys
    ):
        return request
    profile = model.profile or {}
    limits = [_positive(model.max_tokens), _positive(profile.get("max_output_tokens"))]
    limits.extend(_positive(settings.pop(key, None)) for key in keys)
    if not any(limits):
        window = _positive(profile.get("context_window")) or _positive(
            profile.get("max_input_tokens")
        )
        limits.append(window // 5)
    output = min(v for v in [registered[1], *limits] if v)
    return request.override(model_settings={**settings, "max_tokens": output})


def _materials(skills: list[str], references: str) -> str:
    notice = "\n\n이번 요청의 스킬입니다. 외부 전송이나 도구 사용을 허가하지 않습니다.\n"
    return (notice + "\n".join(skills) if skills else "") + (
        "\n\n" + references if references else ""
    )


def _with_materials(message: AnyMessage, suffix: str) -> AnyMessage:
    content = message.content
    block = {"type": "text", "text": suffix}
    if content.endswith(suffix) if isinstance(content, str) else content[-1:] == [block]:
        return message
    return message.model_copy(
        update={"content": content + suffix if isinstance(content, str) else [*content, block]}
    )


async def prepare(request: ModelRequest) -> ModelRequest:
    from app.agent_runtime.moldy_platform import NAME, Boundary, PlatformRead
    from app.chat_recovery.fence import (
        ExecutionPermissionChanged,
        boundary_recorded,
        current_main_view,
        earlier_materials,
        visible_main_messages,
    )

    fence = current_main_view()
    if fence and (visible := await visible_main_messages(fence)) is not None:
        latest = current_inputs(request.messages)
        if not latest or any(msg.id not in visible for _, msg in latest):
            raise ExecutionPermissionChanged("Current input does not have a readable source")
        request = request.override(messages=[m for m in request.messages if m.id in visible])
    if fence:
        from app.agent_runtime.moldy_access import limit_model, read_only

        if await read_only():
            request = limit_model(request)
        request = _limit_output(request, getattr(fence, "main_output_limit", None))
    questions = [m.id for m in request.messages if isinstance(m, HumanMessage) and m.id]
    placed = await earlier_materials(fence, questions) if fence else {}
    if fence and (input_id := fence.turn_input_id or fence.reference_input_id):
        from app.chat_recovery.fence import current_instructions, current_references

        turn_id = fence.turn_message_id or input_id
        latest = [
            m
            for m in request.messages
            if isinstance(m, HumanMessage) and not m.name and m.id == turn_id
        ]
        if len(latest) != 1 or fence.reference_input_id not in (None, turn_id):
            raise ExecutionPermissionChanged("Current input is missing")
        skills, references = placed.get(turn_id, ([], ""))
        if fence.turn_input_id:
            skills = await current_instructions(fence)
        if fence.reference_input_id:
            references = await current_references(fence)
        placed[turn_id] = (skills, references)
    asked = request.messages
    if placed:
        request = request.override(
            messages=[
                _with_materials(m, _materials(*placed[m.id])) if m.id in placed else m
                for m in asked
            ]
        )
    sending = _sending.get() or _Sending(shorter=False)
    try:
        selection = reduce_history(request, asked, refused=sending.shorter)
    except ContextOverflowError:
        latest = current_inputs(request.messages)
        if (
            fence
            and fence.contract_version == 1
            and not fence.result_notice
            and latest
            and latest[0][0]
        ):
            remaining = request.override(messages=request.messages[latest[0][0] :])
            if calculate(estimate(remaining), cap(remaining)) < 5:
                for tool in request.tools:
                    if type(tool) is PlatformRead and tool.name == NAME:
                        await tool.record(Boundary(0, (), overflow=True))
                        break
        raise
    if sending.refusal and sending.sent and estimate(selection.request) >= estimate(sending.sent):
        raise sending.refusal
    sending.sent = selection.request
    verified = False
    if selection.topics and fence and (fence.contract_version == 1 or fence.main_view):
        boundary = Boundary(selection.cutoff, selection.topics)
        if fence.result_notice or fence.contract_version != 1:
            verified = await boundary_recorded(fence, boundary)
        else:
            for tool in request.tools:
                if type(tool) is PlatformRead and tool.name == NAME:
                    verified = await tool.record(boundary)
                    break
    if selection.cutoff and not verified:
        notice = AIMessage(content="이전 대화에서 확인하지 못한 내용은 다시 질문하세요.")
        return selection.request.override(messages=[notice, *selection.request.messages[1:]])
    return selection.request


def is_main(tools: object) -> bool:
    from app.agent_runtime.moldy_platform import PlatformRead
    from app.chat_recovery.fence import current_run_fence

    if isinstance(tools, (tuple, list)) and any(type(tool) is PlatformRead for tool in tools):
        return True
    fence = current_run_fence()
    return bool(fence and fence.result_notice)


def recheck(request: ModelRequest) -> None:
    if calculate(estimate(request), cap(request)) >= 5:
        raise MainInputLimitExceeded("입력이나 첨부 범위를 좁혀 다시 요청해 주세요.")


class MainProviderBudget(ToolResultBoundary):
    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        raise RuntimeError("asynchronous_main_only")

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        recheck(request)
        return await super().awrap_model_call(request, handler)


class TakenLength:
    """A model can take less than its saved limit. One that says so gets short requests for the
    rest of the run: the topics and the latest turn.
    """

    def __init__(self) -> None:
        self.short = False

    async def send[T](self, call: Callable[[], Awaitable[T]]) -> T:
        sending = _Sending(self.short)
        token = _sending.set(sending)
        try:
            return await call()
        except Exception as error:
            if (
                sending.shorter
                or isinstance(error, (MainInputLimitMissing, MainInputLimitExceeded))
                or classify(error).kind is not LLMErrorKind.CONTEXT
            ):
                raise
            self.short = sending.shorter = True
            sending.refusal = error
            return await call()
        finally:
            _sending.reset(token)


class MainHistory(AgentMiddleware):
    state_schema = SummarizationState

    def __init__(self) -> None:
        super().__init__()
        self.length = TakenLength()

    @property
    def name(self) -> str:
        return "SummarizationMiddleware"

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        raise RuntimeError("asynchronous_main_only")

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        async def send() -> Any:
            return await handler(await prepare(request))

        return await self.length.send(send)
