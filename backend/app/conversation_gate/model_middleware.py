"""Gate the ordinary chat model call at the installed Deep Agents middleware slots."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from deepagents.middleware.summarization import SummarizationState
from langchain.agents.middleware import (
    AgentMiddleware,
    ModelRefusalMiddleware,
    PIIDetectionError,
    PIIMiddleware,
)
from langchain.agents.middleware.types import (
    AgentState,
    ExtendedModelResponse,
    ModelRequest,
    ModelResponse,
    hook_config,
)
from langchain_anthropic import ChatAnthropic
from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables.config import ensure_config, var_child_runnable_config
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI
from langgraph.runtime import Runtime
from langgraph.types import Command

from app.agent_runtime.message_ids import is_unnamed
from app.agent_runtime.moldy_budget import TakenLength, is_main
from app.agent_runtime.runtime.model_refusal import raise_if_filtered
from app.agent_runtime.runtime.model_response_content import (
    has_cut_tool_call,
    has_visible_ai_content,
    hit_output_limit,
)
from app.agent_runtime.runtime.placed_context import in_front
from app.agent_runtime.runtime.tool_result_boundary import mark_tool_results
from app.chat_recovery.fence import current_run_fence
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.history_ids import delegated_input_scope, saved_history_scope
from app.conversation_gate.history_messages import safe_history_message, tool_history_text
from app.conversation_gate.model_messages import message_text, safe_message, without_thinking
from app.conversation_gate.policy import GatePolicy, saved_content_policy
from app.conversation_gate.room_model_tools import (
    ROOM_QUESTION_GUIDANCE,
    allowed_room_tools,
    checked_room_call,
    require_offered_call,
    room_call_text_fields,
    room_history_tool_texts,
)
from app.conversation_gate.runtime_ids import new_model_call_id
from app.conversation_gate.tool_call_ids import check_call_ids
from app.conversation_runs.room_controls import ROOM_CONTROL_VERSION, supports_room_controls
from app.database import tenant_session
from app.guardrails.history import current_inputs, model_copy
from app.guardrails.middleware import SUMMARIZATION_MIDDLEWARE_NAME, Guard, middleware_name
from app.guardrails.rules import Stage

if TYPE_CHECKING:
    from app.authz.room_execution_context import RoomExecutionContext

CACHING_MIDDLEWARE_NAME = "AnthropicPromptCachingMiddleware"

_build_scope: ContextVar[tuple[GatePolicy | None, RoomExecutionContext | None]] = ContextVar(
    "conversation_gate_model_build", default=(None, None)
)


@contextmanager
def chat_model_build(
    policy: GatePolicy | None, *, room: RoomExecutionContext | None = None
) -> Iterator[None]:
    token = _build_scope.set((policy, room))
    try:
        yield
    finally:
        _build_scope.reset(token)


def current_model_build_policy() -> GatePolicy | None:
    return _build_scope.get()[0]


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


def _is_main(policy: GatePolicy, room: RoomExecutionContext | None, request: ModelRequest) -> bool:
    return room is None and policy.surface == "web_chat" and is_main(request.tools)


async def _check_blocks(guard: Guard | None, texts: list[str], stage: Stage) -> None:
    if guard is None or not texts or not guard.rules.packs_for(stage):
        return
    if any(result.blocked for result in await guard.check(texts, stage, record=False)):
        raise GateRejected(GateReason.POLICY_BLOCKED)


def _web_text(messages: list[Any]) -> tuple[list[Any], dict[int, list[dict[str, Any]]]]:
    from app.agent_runtime.attachment_inputs import is_expanded_image

    projected = []
    images: dict[int, list[dict[str, Any]]] = {}
    for index, message in enumerate(messages):
        if isinstance(message, HumanMessage) and isinstance(message.content, list):
            text = []
            for block in message.content:
                if isinstance(block, dict) and is_expanded_image(block):
                    images.setdefault(index, []).append(block)
                else:
                    text.append(block)
            message = message.model_copy(update={"content": text})
        projected.append(message)
    return projected, images


async def _request(
    policy: GatePolicy,
    request: ModelRequest,
    blocks: Guard | None,
    room: RoomExecutionContext | None,
    *,
    provider: bool = False,
) -> ModelRequest:
    if request.response_format is not None:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    try:
        readable = model_copy(request.messages)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    readable = [without_thinking(m) if isinstance(m, AIMessage) else m for m in readable]
    web = policy.surface == "web_chat"
    images = {}
    if web:
        readable, images = _web_text(list(readable))
    await _check_blocks(blocks, [message_text(m) for _, m in current_inputs(readable)], "input")
    if web:
        tools = [t for t in request.tools if isinstance(t, BaseTool)]
    else:
        tools = allowed_room_tools(policy, room, request.tools)
    if tools and not web:
        from app.agent_runtime.room_peer_tool import RoomPeerTool

        for tool in tools:
            if type(tool) is RoomPeerTool:
                await tool.check_offered_targets()
    names = {tool.name for tool in tools}
    texts = [tool_history_text(m) for m in readable]
    if policy.surface == "room_text":
        texts.extend(room_history_tool_texts(readable, names))
    system = request.system_message
    if provider and web and tools:
        from app.conversation_gate.tool_tickets import MARKER

        if any(isinstance(item, HumanMessage) and MARKER.search(item.text) for item in readable):
            guidance = (
                "For tool calls, copy numbered privacy placeholders from the user's message "
                "verbatim into the corresponding argument, including brackets and number. "
                "Never invent a placeholder or ask for the original value again. The user reviews "
                "the destination before delivery. Clarify ambiguous choices by number."
            )
            system = (
                SystemMessage(content=guidance)
                if system is None
                else system.model_copy(update={"content": message_text(system) + "\n\n" + guidance})
            )
    if provider and not web and "ask_user" in names:
        if system is None:
            system = SystemMessage(content=ROOM_QUESTION_GUIDANCE)
        else:
            system = system.model_copy(
                update={"content": message_text(system) + "\n\n" + ROOM_QUESTION_GUIDANCE}
            )
    if system:
        texts.append(message_text(system))
    await _check_blocks(blocks, texts, "llm_send")
    inputs = current_inputs(readable)
    turn = inputs[0][0] if inputs else 0
    saved = saved_content_policy(policy)
    messages = []
    for index, message in enumerate(readable):
        earlier = index < turn and not isinstance(message, SystemMessage)
        with saved_history_scope(earlier):
            messages.append(
                await safe_history_message(
                    saved if earlier else policy, message, direction="ingress"
                )
            )
    for index, media in images.items():
        messages[index] = messages[index].model_copy(
            update={"content": [{"type": "text", "text": messages[index].content}, *media]}
        )
    if system is not None:
        system = cast(
            SystemMessage,
            await safe_message(
                policy, system, direction="ingress", model_system=web and room is None
            ),
        )
    return request.override(
        messages=messages, system_message=system, tools=list(tools), tool_choice=None
    )


async def _response(
    policy: GatePolicy,
    response: ModelResponse,
    blocks: Guard | None,
    *,
    server_metadata: bool,
    offered: set[str],
    extended_room_controls: bool = False,
) -> ModelResponse:
    """The checked answer. A call cut at the output limit is dropped here, and the blank answer
    keeps the reason so that ``EmptyContentRetryMiddleware`` asks again.
    """
    if response.structured_response is not None or len(response.result) != 1:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    reply = response.result[0]
    if not isinstance(reply, AIMessage):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    reply = without_thinking(reply)
    limited = hit_output_limit(reply)
    if has_cut_tool_call(reply):
        blank = {"content": "", "tool_calls": [], "invalid_tool_calls": [], "additional_kwargs": {}}
        reply = reply.model_copy(update=blank)
    if policy.surface == "web_chat" and reply.tool_calls:
        if any(call["name"] not in offered for call in reply.tool_calls) or len(
            {call.get("id") for call in reply.tool_calls}
        ) != len(reply.tool_calls):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        fields = [json.dumps(call["args"], ensure_ascii=False) for call in reply.tool_calls]
        await _check_blocks(blocks, fields, "tool_args")
        await _check_blocks(blocks, [tool_history_text(reply), *fields], "output")
    elif policy.surface == "room_text" and reply.tool_calls:
        require_offered_call(reply, offered)
        call = reply.tool_calls[0]
        if (
            call["name"] == "ask_user"
            and not extended_room_controls
            and set(call["args"]) - {"question", "options"}
        ):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        fields = room_call_text_fields(call)
        await _check_blocks(blocks, fields, "tool_args")
        await _check_blocks(blocks, [tool_history_text(reply), *fields], "output")
    else:
        await _check_blocks(blocks, [message_text(reply)], "output")
    checked = await safe_message(policy, reply, direction="egress", server_metadata=server_metadata)
    answer = ModelResponse(result=[checked])
    if limited and not has_visible_ai_content(answer):
        checked.response_metadata["finish_reason"] = "length"
    return answer


class _TextHistory(AgentMiddleware):
    state_schema = SummarizationState
    delegated = False
    """This graph is a team member's, so the server gave the IDs of its messages."""

    def __init__(
        self, policy: GatePolicy, blocks: Guard | None, room: RoomExecutionContext | None
    ) -> None:
        self.room = room
        self.policy = policy
        self.blocks = blocks
        self.private_guard: Guard | None = blocks
        self.length = TakenLength()

    @property
    def name(self) -> str:
        return SUMMARIZATION_MIDDLEWARE_NAME

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        from app.team.withdrawn import ask_without

        return await ask_without(request, lambda allowed: self._ask(allowed, handler))

    async def _ask(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        with delegated_input_scope(self.delegated):
            checked = await _request(self.policy, request, self.blocks, self.room)
        offered = {tool.name for tool in checked.tools if isinstance(tool, BaseTool)}
        if _is_main(self.policy, self.room, request):
            response = await self.length.send(lambda: handler(checked))
        else:
            response = await handler(checked)
        if isinstance(response, ExtendedModelResponse):
            if response.command is not None:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            response = response.model_response
        if not isinstance(response, ModelResponse):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        refusals = response.result[1:]
        answer = await _response(
            self.policy,
            replace(response, result=response.result[:1]),
            self.blocks,
            server_metadata=True,
            offered=offered,
            extended_room_controls=(
                self.room is not None and self.room.control_version == ROOM_CONTROL_VERSION
            ),
        )
        return await self._with_refusals(answer, refusals) if refusals else answer

    async def _with_refusals(self, answer: ModelResponse, refusals: list[Any]) -> ModelResponse:
        """``RefusedCalls`` answers calls of this very reply. They are checked as tool results."""
        reply = cast(AIMessage, answer.result[0])
        calls = {call["id"]: call["name"] for call in reply.tool_calls}
        if self.policy.surface != "web_chat" or any(
            not isinstance(item, ToolMessage) or calls.pop(item.tool_call_id, None) != item.name
            for item in refusals
        ):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        await _check_blocks(self.blocks, [message_text(item) for item in refusals], "tool_result")
        checked = [await safe_message(self.policy, item, direction="egress") for item in refusals]
        return ModelResponse(result=[reply, *checked])

    def wrap_tool_call(self, request: Any, handler: Any) -> Any:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        if self.policy.surface == "web_chat":
            from app.conversation_gate.web_content import checked_call

            if not isinstance(request.tool, BaseTool):
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            await _check_blocks(
                self.blocks,
                [json.dumps(request.tool_call["args"], ensure_ascii=False)],
                "tool_args",
            )
            call = await checked_call(self.policy, request.tool_call, {request.tool.name})
        else:
            allowed = allowed_room_tools(self.policy, self.room, [request.tool])
            if not allowed or request.tool_call.get("name") != allowed[0].name:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            await _check_blocks(self.blocks, room_call_text_fields(request.tool_call), "tool_args")
            call = await checked_room_call(self.policy, request.tool_call, direction="egress")
        from app.conversation_gate.private_inputs import tool_scope

        with tool_scope(
            self.policy, self.private_guard, call["id"], request.state.get("messages", ())
        ):
            result = await handler(request.override(tool_call=call))
        update = None
        if self.policy.surface == "web_chat" and isinstance(result, Command):
            from app.conversation_gate.web_content import checked_json

            if call["name"] == "tool_search" and isinstance(result.update, dict):
                result = replace(
                    result,
                    update={k: v for k, v in result.update.items() if k != "tool_search_loaded"},
                )
            if (
                result.graph is not None
                or result.goto
                or result.resume is not None
                or not isinstance(result.update, dict)
                or set(result.update) - {"messages", "todos", "files"}
            ):
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            entries = result.update.get("messages")
            if not isinstance(entries, list) or len(entries) != 1:
                raise GateRejected(GateReason.INVALID_ADMISSION)
            update = await checked_json(
                self.policy,
                {k: v for k, v in result.update.items() if k != "messages"},
                direction="egress",
            )
            result = entries[0]
            if isinstance(result, ToolMessage) and result.name is None:
                result = result.model_copy(update={"name": call["name"]})
        if (
            not isinstance(result, ToolMessage)
            or result.tool_call_id != call["id"]
            or result.name != call["name"]
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        if self.policy.surface == "web_chat" and is_unnamed(result.id):
            result = result.model_copy(update={"id": str(new_model_call_id())})
        await _check_blocks(self.blocks, [message_text(result)], "tool_result")
        checked_result = await safe_message(self.policy, result, direction="egress")
        return (
            checked_result
            if update is None
            else Command(update={**update, "messages": [checked_result]})
        )


class _CachingAfterChecks(AgentMiddleware):
    """Leave Deep Agents' caching slot empty. ``_TextProvider`` marks the checked request instead.

    In this slot the marks would be a setting that the checks reject, and they would replace the
    last tool with a copy, which a Room does not accept as its own tool.
    """

    @property
    def name(self) -> str:
        return CACHING_MIDDLEWARE_NAME


class _TextProvider(ModelRefusalMiddleware):
    """Deep Agents puts the refusal slot inside prompt caching, skills and memory injection."""

    delegated = False

    def __init__(
        self,
        policy: GatePolicy,
        blocks: Guard | None,
        room: RoomExecutionContext | None,
        material_guard: Guard | None,
        legacy_input: tuple[PIIMiddleware, ...],
    ) -> None:
        self.policy = policy
        self.blocks = blocks
        self.room = room
        self.material_guard = material_guard
        self.legacy_input = legacy_input
        self.caching = AnthropicPromptCachingMiddleware(unsupported_model_behavior="ignore")
        self._tool_model: tuple[BaseChatModel, BaseChatModel] | None = None

    @property
    def name(self) -> str:
        return "ModelRefusalMiddleware"

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]
    ) -> ModelResponse:
        if self.room is not None and self.policy.surface == "room_text":
            return await self._room_send(self.room, request, handler)
        return await self._send(request, handler)

    async def _room_send(
        self,
        room: RoomExecutionContext,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
        *,
        supplements: Sequence[HumanMessage] = (),
        call_id: UUID | None = None,
        again: bool = False,
    ) -> ModelResponse:
        from app.conversation_gate.room_model_materials import (
            kept_file_stopped_it,
            room_materials,
            with_materials,
        )

        async with room_materials(room, self.policy, request) as materials:
            documents: dict[str | None, list[HumanMessage]] = {}
            for item in materials:
                told = item.documents
                if self.material_guard is not None or self.legacy_input:
                    check = self._guard_materials if item.selected else self._still_allowed
                    told = await check(told, request)
                documents.setdefault(item.question_id, []).extend(told)
            prompt = with_materials(request, documents)
            if supplements:
                instructions = await self._guard_materials(list(supplements), request)
                prompt = prompt.override(messages=[*prompt.messages, *instructions])
            try:
                return await self._send(prompt, handler, call_id=call_id)
            except Exception:
                if again or not kept_file_stopped_it():
                    raise
        return await self._room_send(room, request, handler, supplements=supplements, again=True)

    async def _still_allowed(
        self, documents: list[HumanMessage], request: ModelRequest
    ) -> list[HumanMessage]:
        """Texts of earlier requests as they were sent, or none once a rule refuses them."""
        try:
            return await self._guard_materials(documents, request)
        except GateRejected as refused:
            if refused.reason is not GateReason.POLICY_BLOCKED:
                raise
            return []

    async def _guard_materials(
        self, documents: list[HumanMessage], request: ModelRequest
    ) -> list[HumanMessage]:
        texts = [message_text(doc) for doc in documents]
        stages: tuple[Stage, ...] = ("input", "llm_send")
        for stage in stages:
            await _check_blocks(self.blocks, texts, stage)
        if any(
            rule.strategy == "block" and any(rule.detector(text) for text in texts)
            for rule in self.legacy_input
        ):
            raise GateRejected(GateReason.POLICY_BLOCKED)
        texts = [
            message_text(await safe_message(self.policy, doc, direction="ingress"))
            for doc in documents
        ]
        for stage in stages:
            if (guard := self.material_guard) is not None and guard.rules.packs_for(stage):
                applied = await guard.check(texts, stage, record=False)
                if any(
                    item.blocked or any(d.action == "approval" for d in item.decisions)
                    for item in applied
                ):
                    raise GateRejected(GateReason.POLICY_BLOCKED)
                texts = [item.text for item in applied]
        safe_docs = [HumanMessage(content=text) for text in texts]
        try:
            for rule in self.legacy_input:
                for index, doc in enumerate(safe_docs):
                    changed = rule.before_model({"messages": [doc]}, request.runtime)
                    if changed and "messages" in changed:
                        safe_docs[index] = changed["messages"][0]
        except PIIDetectionError:
            raise GateRejected(GateReason.POLICY_BLOCKED) from None
        return safe_docs

    async def _send(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
        *,
        call_id: UUID | None = None,
    ) -> ModelResponse:
        if any(
            k not in ("temperature", "top_p", "max_tokens", "max_completion_tokens", "seed")
            or type(v) not in (int, float)
            for k, v in request.model_settings.items()
        ):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        from app.agent_runtime.moldy_budget import prepare, recheck

        main = _is_main(self.policy, self.room, request)
        if main:
            request = await prepare(request)
        with delegated_input_scope(self.delegated):
            checked = await _request(self.policy, request, self.blocks, self.room, provider=True)
        if main:
            recheck(checked)
        if checked.tools:
            model = checked.model
            if self._tool_model is None or self._tool_model[0] is not model:
                options: dict[str, Any] = {"disable_streaming": True}
                if getattr(model, "streaming", False):
                    options["streaming"] = False
                answering = model.model_copy(update=options)
                check_call_ids(answering, self.policy)
                self._tool_model = model, answering
            checked = checked.override(model=self._tool_model[1])
            if (
                self.room is not None
                and self.policy.surface == "room_text"
                and (
                    isinstance(model, ChatAnthropic)
                    or (
                        isinstance(model, ChatOpenAI)
                        and "parallel_tool_calls" not in (model.disabled_params or {})
                    )
                )
            ):
                checked = checked.override(
                    model_settings={**checked.model_settings, "parallel_tool_calls": False}
                )

        async def send(ready: ModelRequest) -> Any:
            return await self.caching.awrap_model_call(mark_tool_results(ready), handler)

        config = ensure_config()
        config["run_id"] = call_id or new_model_call_id()
        token = var_child_runnable_config.set(config)
        try:
            response = raise_if_filtered(await super().awrap_model_call(checked, send))
        finally:
            var_child_runnable_config.reset(token)
        return await _response(
            self.policy,
            response,
            self.blocks,
            server_metadata=False,
            offered={tool.name for tool in checked.tools if isinstance(tool, BaseTool)},
            extended_room_controls=(
                self.room is not None and self.room.control_version == ROOM_CONTROL_VERSION
            ),
        )


class _RoomTextProvider(_TextProvider):
    """Bring an authenticated follow-up into the next provider request in this assignment."""

    _registered_for: tuple[UUID, int] | None = None
    _unused: tuple[str, Any, str] | None = None
    """The model step, send and reply id of a follow-up whose answer could not be used."""

    async def _register_receiver(self) -> None:
        from app.services.room_followup_runtime import register_followup_runtime

        room = self.room
        if room is None or room.run_id is None:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        fence = current_run_fence()
        owner = (fence.run_id, fence.generation) if fence else (room.run_id, 0)
        if owner == self._registered_for:
            return
        async with tenant_session(room) as db:
            await register_followup_runtime(db, room, room.run_id)
            await db.commit()
        self._registered_for = owner

    async def abefore_agent(self, state: AgentState, runtime: Runtime) -> None:
        await self._register_receiver()

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        from app.conversation_gate.room_model_supplements import (
            confirm_supplement_reply,
            current_supplement_send,
            room_supplements,
            told_supplements,
        )

        room = self.room
        if room is None or self.policy.surface != "room_text":
            raise GateRejected(GateReason.INVALID_ADMISSION)
        await self._register_receiver()
        answered = frozenset(m.id for m in request.messages if isinstance(m, AIMessage) and m.id)
        call_id = send_id = new_model_call_id()
        step = ensure_config().get("metadata", {}).get("langgraph_checkpoint_ns")
        unused, self._unused = self._unused, None
        if unused is not None and unused[0] == step:
            send_id = unused[1].call_id
        placed: dict[str | None, list[HumanMessage]] = {}
        for reply_id, told in await told_supplements(room, answered=answered):
            placed.setdefault(reply_id, []).extend(await self._still_allowed([told], request))
        request = request.override(messages=in_front(request.messages, placed))
        async with room_supplements(room, self.policy, answered=answered, call_id=send_id) as rows:
            response = await self._room_send(
                room, request, handler, supplements=rows, call_id=call_id
            )
            if rows:
                [reply] = response.result
                if not reply.id or any(m.id == reply.id for m in request.messages):
                    raise GateRejected(GateReason.INVALID_ADMISSION)
                if step and not has_visible_ai_content(response):
                    self._unused = step, current_supplement_send(), reply.id
                else:
                    await confirm_supplement_reply(room, call_id=send_id, reply_id=reply.id)
            return response

    @hook_config(can_jump_to=["model"])
    async def aafter_agent(self, state: AgentState, runtime: Runtime) -> dict[str, Any] | None:
        from app.conversation_gate.room_model_supplements import (
            confirm_supplement_reply,
            has_pending_supplements,
        )

        last = state["messages"][-1] if state["messages"] else None
        unused, self._unused = self._unused, None
        if self.room is not None and unused and last is not None and last.id == unused[2]:
            await confirm_supplement_reply(
                self.room, call_id=unused[1].call_id, reply_id=unused[2], send=unused[1]
            )
        if (
            self.room is not None
            and isinstance(last, AIMessage)
            and not last.tool_calls
            and await has_pending_supplements(self.room)
        ):
            return {"jump_to": "model"}
        return None


def text_model_stack(
    middleware: Sequence[Any], policy: GatePolicy, guard: Guard | None
) -> list[Any]:
    blocks = None
    if guard is not None:
        rules = tuple(rule for rule in guard.rules.rules if rule.action == "block")
        if rules:
            blocks = Guard(replace(guard.rules, rules=rules), guard.tenant_id)
    room = _build_scope.get()[1]
    material_guard = irreversible_guard(guard) if room is not None and guard is not None else None
    legacy_input = tuple(
        item for item in middleware if isinstance(item, PIIMiddleware) and item.apply_to_input
    )
    provider = (
        _RoomTextProvider
        if room is not None
        and policy.surface == "room_text"
        and supports_room_controls(room.control_version)
        else _TextProvider
    )
    history = _TextHistory(policy, blocks, room)
    if guard is not None and policy.surface == "web_chat":
        restrictions = tuple(
            replace(rule, action="block")
            for rule in guard.rules.rules
            if "tool_args" in rule.stages
            and rule.action not in ("warn", "approval")
            and not (rule.action == "pseudonymize" and rule.restore_for_tools)
        )
        history.private_guard = Guard(replace(guard.rules, rules=restrictions), guard.tenant_id)
    return [
        *(
            item
            for item in middleware
            if middleware_name(item) not in (SUMMARIZATION_MIDDLEWARE_NAME, CACHING_MIDDLEWARE_NAME)
        ),
        history,
        _CachingAfterChecks(),
        provider(policy, blocks, room, material_guard, legacy_input),
    ]


def child_text_model_stack(
    middleware: Sequence[Any], policy: GatePolicy, guard: Guard | None
) -> list[Any]:
    """A team member's middleware with the root's checks in the slots they check.

    A child compiled ahead of the run already has Deep Agents' own entries there.
    """
    from app.agent_runtime.delegated_child_control import ChildInstructionMiddleware

    history, caching, provider = text_model_stack(middleware, policy, guard)[-3:]
    history.delegated = provider.delegated = True
    checks = {item.name: item for item in (history, caching, provider)}
    for item in middleware:
        if isinstance(item, ChildInstructionMiddleware):
            item.policy = policy
    kept = [checks.pop(middleware_name(item) or "", item) for item in middleware]
    return [*kept, *checks.values()]
