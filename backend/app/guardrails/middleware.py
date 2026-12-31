"""Guardrail middleware: check what goes to the model and to tools (guardrail-minimum-plan.md §3).

Stages covered here:

* ① ``input`` — the current user request and its staged directives before model dispatch; a block
  answers with a notice instead of calling the model, a warning is only recorded.
* ② ``llm_send`` — ``awrap_model_call`` changes only this call's copy of the messages;
  the stored history, checkpoint and screen keep the original values (plan §3.1). A block
  answers with a notice instead of calling the model.
* ③ ``tool_args`` / ④ ``tool_result`` — ``awrap_tool_call`` checks the arguments before the
  tool runs (a block returns a tool error the model can read) and the result before the
  model or the stored history sees it.

Deep Agents puts custom middleware *inside* its summarizer, whose summary call goes to the
model on its own. ``GuardedSummarizationMiddleware`` takes the summarizer's name, so it
replaces it in place and runs the same ② check first (plan §3.4.1). Only the async agent
API is guarded; the sync hooks refuse rather than run unchecked.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any, cast

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from deepagents.middleware.summarization import SummarizationState
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import (
    ExtendedModelResponse,
    ModelRequest,
    ModelResponse,
)
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    BaseMessage,
    ToolMessage,
)
from langgraph.types import Command

from app.agent_runtime.message_ids import is_unnamed
from app.approvals.guarded_arguments import guarded_call
from app.guardrails.actions import (
    Applied,
    Decision,
    apply,
    approval_refusal,
    block_notice,
    label,
)
from app.guardrails.approval import approval_entities
from app.guardrails.checkpoint_input import checkpoint_refusal
from app.guardrails.checkpoint_tool_calls import pending_call_refusal, protect_tool_calls
from app.guardrails.detectors import Finding, argument_findings, mask_secret_spans
from app.guardrails.events import EventLog, RunScope, trace
from app.guardrails.history import (
    BLOCKED_ARGS,
    BLOCKED_INPUTS,
    BLOCKED_RESULT,
    BLOCKED_SLOTS,
    Slot,
    current_inputs,
    leaves,
    message_texts,
    model_copy,
    note_refused_input,
    rebuild,
    replace_leaf,
    text_digest,
)
from app.guardrails.model_pack import detect_texts
from app.guardrails.pseudonyms import Pseudonyms
from app.guardrails.rules import RuleSet, Stage
from app.guardrails.stream import GuardrailStreamTransformer
from app.guardrails.warning_history import replace_prior_warnings
from app.security import key_provider

logger = logging.getLogger(__name__)

SUMMARIZATION_MIDDLEWARE_NAME = "SummarizationMiddleware"
_CACHE_SIZE = 2048
_SYNC_REFUSAL = "guardrails run on the async agent API only (ainvoke / astream)"


def hash_key(tenant_id: uuid.UUID | None) -> bytes:
    """The company's HMAC key for the ``hash`` action, derived from the active master key.

    Per company, so the same value hashes differently in two companies; a small value space
    (RRN) cannot be reversed by hashing every candidate without the key. Rotating the master
    key changes the tokens.
    """
    info = f"moldy-guardrail-hash|{tenant_id or 'platform'}".encode()
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(
        key_provider.get_active_key().raw
    )


def _masked_secrets(
    stored: Sequence[BaseMessage],
    readable: Sequence[BaseMessage],
    refused: Sequence[tuple[Slot, str, Applied]],
) -> list[BaseMessage]:
    """The stored messages with a refused secret masked, so it is not kept in clear.

    Only a text the stored message holds as the request sent it is masked: the request's copy
    may carry attachment text and other rewrites that must not be written back.
    """
    by_id = {message.id: message for message in stored if message.id is not None}
    edits: dict[str, dict[Slot, str]] = {}
    for slot, text, result in refused:
        original = by_id.get(readable[slot.message].id or "")
        if original is None:
            continue
        here = Slot(0, slot.kind, slot.key)
        if dict(message_texts(0, original)).get(here) != text:
            continue
        spans = sorted(
            (d for d in result.decisions if d.action == "block" and d.entity == "SECRET"),
            key=lambda d: d.start,
            reverse=True,
        )
        for d in spans:
            text = f"{text[: d.start]}[{label(d.entity)}]{text[d.end :]}"
        if spans and original.id is not None:
            edits.setdefault(original.id, {})[here] = text
    return [rebuild(by_id[message_id], changes) for message_id, changes in edits.items()]


@dataclass
class Guard:
    """One run's rules, company key and detection cache, shared by every hook of the run."""

    rules: RuleSet
    tenant_id: uuid.UUID | None
    scope: RunScope | None = None
    interactive: bool = True
    decisions: list[Decision] = field(default_factory=list)
    _cache: OrderedDict[str, list[Finding]] = field(default_factory=OrderedDict)
    _key: bytes | None = None
    _log: EventLog | None = None
    pseudonyms: Pseudonyms = field(init=False)
    _input_decisions: dict[str, tuple[Decision, ...]] = field(default_factory=dict)
    _input_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def __post_init__(self) -> None:
        if self.scope is not None:
            self._log = EventLog(self.scope)
        self.pseudonyms = Pseudonyms(lambda: self.key, self.scope)

    @property
    def key(self) -> bytes:
        if self._key is None:
            self._key = hash_key(self.tenant_id)
        return self._key

    async def _findings(
        self,
        texts: Sequence[str],
        stage: Stage,
        tool_paths: Sequence[tuple[object, ...]] | None = None,
    ) -> list[list[Finding]]:
        """Detection per text; a text already seen this run is not detected again."""
        packs = self.rules.packs_for(stage)
        digests = [hashlib.sha256(f"{stage}\x00{t}".encode()).hexdigest() for t in texts]
        missing = [i for i, d in enumerate(digests) if d not in self._cache]
        if missing and packs:
            fresh = await detect_texts([texts[i] for i in missing], packs)
            for i, found in zip(missing, fresh, strict=True):
                self._cache[digests[i]] = found
                while len(self._cache) > _CACHE_SIZE:
                    self._cache.popitem(last=False)
        findings = [self._cache.get(d, []) for d in digests]
        if stage == "tool_args" and tool_paths is not None:
            return [
                argument_findings(path, text, found)
                for path, text, found in zip(tool_paths, texts, findings, strict=True)
            ]
        return findings

    async def check(
        self,
        texts: Sequence[str],
        stage: Stage,
        *,
        record: bool = True,
        message_ids: Sequence[str | None] | None = None,
        tool_paths: Sequence[tuple[object, ...]] | None = None,
    ) -> list[Applied]:
        """``record=False`` for display copies (the stream) of something already recorded."""
        if any(r.action == "pseudonymize" and stage in r.stages for r in self.rules.rules):
            await self.pseudonyms.load()
        if not record:
            return self._apply(texts, stage, await self._findings(texts, stage, tool_paths))
        run_id = self.scope.run_id if self.scope is not None else None
        with trace(run_id, stage, self.rules.template) as summary:
            results = self._apply(texts, stage, await self._findings(texts, stage, tool_paths))
            summary["decisions"] = sum(len(r.decisions) for r in results)
            summary["blocked"] = any(r.blocked for r in results)
        if self._log is not None:
            self._log.add(self.rules, stage, texts, results, self.key, message_ids)
        for result in results:
            self.decisions.extend(result.decisions)
        if any(result.decisions for result in results):
            logger.info(
                "guardrail decisions stage=%s template=%s %s",
                stage,
                self.rules.template,
                sorted({(d.rule, d.entity, d.action) for r in results for d in r.decisions}),
            )
        return results

    def _apply(
        self, texts: Sequence[str], stage: Stage, findings: list[list[Finding]]
    ) -> list[Applied]:
        return [
            apply(
                text,
                found,
                self.rules,
                stage,
                self.key,
                lambda entity, value, rule, text=text: self.pseudonyms.token_for(
                    entity, value, style=rule.pseudonym_style, context=text
                ),
            )
            for text, found in zip(texts, findings, strict=True)
        ]

    async def flush(self) -> None:
        """Write this hook's records and new pseudonyms (best effort)."""
        if self._log is not None:
            await self._log.flush()
        await self.pseudonyms.flush()

    async def restore(self, text: str, *, for_tools: bool = False) -> str:
        """Pseudonyms back to values: always for the user; for tools only where a rule says so."""
        await self.pseudonyms.load()
        if not for_tools:
            return self.pseudonyms.restore(text)
        return self.pseudonyms.restore(
            text, keep=lambda entity: not self._restores_for_tools(entity)
        )

    async def approval_arguments(self, args: Any) -> Any:
        """Preview the arguments of this card using the same tool policy as dispatch."""
        if not any(rule.restore_for_tools for rule in self.rules.rules):
            return args
        entries = leaves(args)
        restored = [await self.restore(text, for_tools=True) for _, text in entries]
        if restored == [text for _, text in entries]:
            return args
        results = await self.check(
            restored, "tool_args", record=False, tool_paths=[path for path, _ in entries]
        )
        if any(result.blocked for result in results):
            return args
        return _with_tool_values(args, entries, results)

    def _restores_for_tools(self, entity: str) -> bool:
        return any(
            rule.action == "pseudonymize"
            and rule.restore_for_tools
            and (rule.entities is None or entity in rule.entities)
            for rule in self.rules.rules
        )

    async def guard_messages(
        self, messages: Sequence[BaseMessage]
    ) -> tuple[list[Any], tuple[Decision, ...], list[tuple[Slot, str, Applied]]]:
        """② Return a changed copy of ``messages``, the decisions and the refused texts.

        The input is untouched.
        """
        slots = [pair for i, m in enumerate(messages) for pair in message_texts(i, m)]
        results = await self.check(
            [text for _, text in slots],
            "llm_send",
            message_ids=[messages[slot.message].id for slot, _ in slots],
        )
        changes: dict[int, dict[Slot, str]] = {}
        decisions: list[Decision] = []
        refused: list[tuple[Slot, str, Applied]] = []
        for (slot, text), result in zip(slots, results, strict=True):
            decisions.extend(result.decisions)
            if result.blocked:
                refused.append((slot, text, result))
            if result.text != text:
                changes.setdefault(slot.message, {})[slot] = result.text
        guarded = [rebuild(m, changes[i]) if i in changes else m for i, m in enumerate(messages)]
        return guarded, tuple(decisions), refused

    async def check_input(
        self, messages: Sequence[BaseMessage]
    ) -> tuple[list[str | int], tuple[Decision, ...]]:
        """Check every input in the current group and return the IDs and reasons for a refusal."""
        if not self.rules.packs_for("input"):
            return [], ()
        inputs: list[tuple[str | int, str]] = []
        texts: dict[str, str] = {}
        for offset, (_index, human) in enumerate(current_inputs(messages)):
            text = "\n".join(value for _, value in message_texts(0, human))
            if text:
                digest = hashlib.sha256(f"{human.id or offset}\0{text}".encode()).hexdigest()
                inputs.append((human.id or offset, digest))
                texts[digest] = text
        async with self._input_lock:
            fresh = {key: text for key, text in texts.items() if key not in self._input_decisions}
            if fresh:
                identities = {
                    key: message_id if isinstance(message_id, str) else None
                    for message_id, key in inputs
                }
                checked = await self.check(
                    list(fresh.values()), "input", message_ids=[identities[key] for key in fresh]
                )
                self._input_decisions.update(
                    (key, result.decisions) for key, result in zip(fresh, checked, strict=True)
                )
        blocked_ids: list[str | int] = []
        decisions: list[Decision] = []
        for message_id, digest in inputs:
            result = self._input_decisions[digest]
            if any(item.action == "block" for item in result):
                blocked_ids.append(message_id)
            decisions.extend(result)
        return blocked_ids, tuple(decisions)

    async def guard_request(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[Any]],
        *,
        aligned: bool = False,
    ) -> Any:
        """``aligned`` preserves message positions for the summarizer's cutoff."""
        blocked_ids, attempted = checkpoint_refusal(request.messages)
        if not blocked_ids:
            blocked_ids, attempted = await self.check_input(request.messages)
        if blocked_ids:
            note_refused_input(request.messages, denied_ids=blocked_ids)
            refusal = AIMessage(
                content=block_notice(attempted, "input", self.rules),
                response_metadata={BLOCKED_INPUTS: blocked_ids},
            )
            response = ModelResponse(result=[refusal])
            if any(d.action == "block" and d.entity == "SECRET" for d in attempted):
                stored = (getattr(request, "state", None) or {}).get("messages") or []
                masked_inputs = []
                for offset, (_, human) in enumerate(current_inputs(stored)):
                    if (human.id or offset) not in blocked_ids:
                        continue
                    changes = {
                        slot: masked
                        for slot, text in message_texts(0, human)
                        if (masked := mask_secret_spans(text)) != text
                    }
                    if changes:
                        masked_inputs.append(rebuild(human, changes))
                if masked_inputs:
                    return ExtendedModelResponse(
                        model_response=response, command=Command(update={"messages": masked_inputs})
                    )
            return response
        readable = model_copy(request.messages, aligned=aligned)
        messages, decisions, refused = await self.guard_messages(readable)
        if not refused:
            messages = await replace_prior_warnings(self, readable, messages)
            return await handler(request.override(messages=messages))
        refused_indices = {slot.message for slot, _, _ in refused}
        denied_inputs = [
            human.id or offset
            for offset, (index, human) in enumerate(current_inputs(readable))
            if index in refused_indices
        ]
        if denied_inputs:
            note_refused_input(request.messages, denied_ids=denied_inputs)
        notice = AIMessage(
            content=block_notice(decisions, "llm_send", self.rules),
            response_metadata={
                BLOCKED_SLOTS: [
                    {
                        "id": readable[slot.message].id,
                        "kind": slot.kind,
                        "key": list(slot.key),
                        "digest": text_digest(text),
                    }
                    for slot, text, _ in refused
                    if readable[slot.message].id is not None
                ]
            },
        )
        response = ModelResponse(result=[notice])
        state = getattr(request, "state", None) or {}
        masked = _masked_secrets(state.get("messages") or [], readable, refused)
        if not masked:
            return response
        return ExtendedModelResponse(
            model_response=response, command=Command(update={"messages": masked})
        )


def _with_tool_values(
    args: Any, entries: list[tuple[tuple[Any, ...], str]], results: list[Applied]
) -> Any:
    for (path, text), result in zip(entries, results, strict=True):
        if result.text != text:
            args = replace_leaf(args, path, result.text)
    return args


_ToolHandler = Callable[[Any], Awaitable[Any]]
_ToolWrapper = Callable[[Any, _ToolHandler], Awaitable[Any]]


class GuardrailMiddleware(AgentMiddleware):
    """② and ⑤ around the model call (inside the attachment middleware), ③④ around tools.

    ⑤ is checked twice: the stream transformer guards what streams to the user, and the
    model response is checked here before the graph stores it.
    """

    apply_approved_edit: _ToolWrapper | None = None
    review_guarded_call: _ToolWrapper | None = None

    def __init__(self, guard: Guard) -> None:
        super().__init__()
        self.guard = guard
        if guard.rules.packs_for("output") or guard.rules.packs_for("tool_result"):
            self.transformers = (partial(GuardrailStreamTransformer, guard=_StreamGuard(guard)),)

    @property
    def name(self) -> str:
        return "GuardrailMiddleware"

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        raise RuntimeError(_SYNC_REFUSAL)

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        try:
            response = await self.guard.guard_request(request, handler)
            if isinstance(response, ExtendedModelResponse):
                checked = await self._guard_response(response.model_response)
                return ExtendedModelResponse(model_response=checked, command=response.command)
            if isinstance(response, ModelResponse):
                return await self._guard_response(response)
            return response
        finally:
            await self.guard.flush()

    async def _guard_response(self, response: ModelResponse) -> ModelResponse:
        """⑤ The answer as the graph stores it: AI text only (tool-call args go through ③)."""
        result: list[BaseMessage] = []
        changed = False
        for message in response.result:
            if isinstance(message, AIMessage):
                protected = await protect_tool_calls(self.guard, message)
                changed |= protected is not message
                message = protected
                slots = [
                    (slot, text) for slot, text in message_texts(0, message) if slot.kind != "arg"
                ]
                restored = [await self.guard.restore(text) for _, text in slots]
                checked = await self.guard.check(
                    restored, "output", message_ids=[message.id] * len(restored)
                )
                if any(r.blocked for r in checked):
                    notice = block_notice(
                        tuple(d for r in checked for d in r.decisions), "output", self.guard.rules
                    )
                    message = AIMessage(
                        content=notice,
                        id=message.id,
                        response_metadata={BLOCKED_SLOTS: []},
                        usage_metadata=message.usage_metadata,
                    )
                    changed = True
                else:
                    edits = {
                        slot: r.text
                        for (slot, text), r in zip(slots, checked, strict=True)
                        if r.text != text
                    }
                    if edits:
                        message = rebuild(message, edits)
                        changed = True
            result.append(message)
        if not changed:
            return response
        return ModelResponse(result=result, structured_response=response.structured_response)

    def wrap_tool_call(self, request: Any, handler: Any) -> Any:
        raise RuntimeError(_SYNC_REFUSAL)

    async def awrap_tool_call(self, request: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        try:
            if edit := self.apply_approved_edit:

                async def guarded(edited: Any) -> Any:
                    return await self._guard_tool_call(edited, handler)

                return await edit(request, guarded)
            if review := self.review_guarded_call:

                async def checked(guarded: Any) -> Any:
                    return await review(guarded, handler)

                return await self._guard_tool_call(request, checked)
            return await self._guard_tool_call(request, handler)
        finally:
            await self.guard.flush()

    async def _guard_tool_call(self, request: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        if (denial := pending_call_refusal(request)) is not None:
            return denial
        call = request.tool_call
        arg_leaves = leaves(call.get("args"))
        restored = [await self.guard.restore(text, for_tools=True) for _, text in arg_leaves]
        results = await self.guard.check(
            restored,
            "tool_args",
            message_ids=[call.get("id")] * len(restored),
            tool_paths=[path for path, _ in arg_leaves],
        )
        decisions = tuple(d for r in results for d in r.decisions)
        if any(d.action == "block" for d in decisions):
            return ToolMessage(
                content=block_notice(decisions, "tool_args", self.guard.rules)
                + " 같은 인자로 다시 시도하지 마세요.",
                tool_call_id=call["id"],
                name=call.get("name"),
                status="error",
                response_metadata={
                    BLOCKED_ARGS: [
                        list(path)
                        for (path, _), result in zip(arg_leaves, results, strict=True)
                        if result.blocked
                    ]
                },
            )
        if any(d.action == "approval" for d in decisions) and not (
            self.guard.interactive and approval_entities(self.guard.rules, call.get("args"))
        ):
            return ToolMessage(
                content=approval_refusal(decisions),
                tool_call_id=call["id"],
                name=call.get("name"),
                status="error",
            )
        args = _with_tool_values(call.get("args"), arg_leaves, results)
        if args is not call.get("args"):
            request = request.override(tool_call={**call, "args": args})
            shown = args
            for (path, original), text in zip(arg_leaves, restored, strict=True):
                if text != original:
                    shown = replace_leaf(shown, path, original)
            if shown is not args and call.get("id"):
                with guarded_call(call["id"], shown, args):
                    return await self._guard_result(await handler(request))
        return await self._guard_result(await handler(request))

    async def _guard_result(self, response: Any) -> Any:
        if isinstance(response, ToolMessage):
            return await self._guard_tool_message(response)
        if isinstance(response, Command) and isinstance(response.update, dict):
            messages = response.update.get("messages")
            if isinstance(messages, list):
                guarded = [
                    await self._guard_tool_message(m) if isinstance(m, ToolMessage) else m
                    for m in messages
                ]
                return Command(
                    graph=response.graph,
                    update={**response.update, "messages": guarded},
                    resume=response.resume,
                    goto=response.goto,
                )
        return response

    async def _guard_tool_message(self, message: ToolMessage) -> ToolMessage:
        from app.guardrails.public_sources import safe_tool_result

        message = safe_tool_result(message)
        slots = message_texts(0, message)
        results = await self.guard.check(
            [text for _, text in slots],
            "tool_result",
            message_ids=[message.tool_call_id if is_unnamed(message.id) else message.id]
            * len(slots),
        )
        if any(r.blocked for r in results):
            notice = block_notice(
                tuple(d for r in results for d in r.decisions), "tool_result", self.guard.rules
            )
            return message.model_copy(
                update={
                    "content": notice,
                    "artifact": None,
                    "response_metadata": {**message.response_metadata, BLOCKED_RESULT: True},
                }
            )
        changes = {
            slot: result.text
            for (slot, text), result in zip(slots, results, strict=True)
            if result.text != text
        }
        return rebuild(message, changes) if changes else message


class GuardedSummarizationMiddleware(AgentMiddleware):
    """The Deep Agents summarizer behind the same ② check (replaces it by name, in place)."""

    state_schema = SummarizationState

    def __init__(self, inner: AgentMiddleware, guard: Guard) -> None:
        super().__init__()
        self.inner = inner
        self.guard = guard

    @property
    def name(self) -> str:
        return SUMMARIZATION_MIDDLEWARE_NAME

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        raise RuntimeError(_SYNC_REFUSAL)

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        from app.team.withdrawn import ask_without

        async def ask(allowed: ModelRequest) -> Any:
            return await self.guard.guard_request(
                allowed, lambda guarded: self.inner.awrap_model_call(guarded, handler), aligned=True
            )

        try:
            return await ask_without(request, ask)
        finally:
            await self.guard.flush()


class RefusalCopySummarizationMiddleware(AgentMiddleware):
    """The summarizer of a run without a guardrail, reading refused turns as placeholders.

    A model provider's refusal is recorded whether or not a guardrail runs (A2), and the
    summarizer sits outside the refusal middleware, so it would otherwise send the refused
    request to the summary model again and write it into the offloaded history.
    """

    state_schema = SummarizationState

    def __init__(
        self,
        inner: AgentMiddleware | None = None,
        *,
        create: Callable[[], AgentMiddleware] | None = None,
    ) -> None:
        """``inner``: the summarizer it wraps; ``create``: build it on first use instead.

        Deep Agents builds the default summarizer only inside its own graph; taking its
        slot by name means building the same one, which waits for the first model call.
        """
        super().__init__()
        if (inner is None) == (create is None):
            raise ValueError("pass the summarizer or how to create it")
        self._inner = inner
        self._create = create

    @property
    def name(self) -> str:
        return SUMMARIZATION_MIDDLEWARE_NAME

    @property
    def inner(self) -> AgentMiddleware:
        if self._inner is None and self._create is not None:
            self._inner = self._create()
        return cast(AgentMiddleware, self._inner)

    @staticmethod
    def _readable(request: ModelRequest) -> ModelRequest:
        return request.override(
            messages=cast(list[AnyMessage], model_copy(request.messages, aligned=True))
        )

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        return self.inner.wrap_model_call(self._readable(request), handler)

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        from app.team.withdrawn import ask_without

        return await ask_without(
            request, lambda one: self.inner.awrap_model_call(self._readable(one), handler)
        )


class _StreamGuard:
    """The run's guard for display copies: same rules and cache, decisions not recorded twice."""

    def __init__(self, guard: Guard) -> None:
        self._guard = guard
        self.rules = guard.rules

    async def check(self, texts: Sequence[str], stage: Stage) -> list[Applied]:
        restored = [await self._guard.restore(text) for text in texts]
        return await self._guard.check(restored, stage, record=False)


def middleware_name(item: Any) -> str | None:
    name = getattr(item, "name", None)
    return name if isinstance(name, str) else None


def guard_stack(
    middleware: Sequence[Any],
    guard: Guard,
    *,
    create_summarizer: Callable[[], AgentMiddleware],
) -> list[Any]:
    """``middleware`` with the guardrail appended and the summarizer guarded.

    A summarizer already in the list (Moldy's actor-scoped child summarizer) is wrapped;
    otherwise one is created and wrapped, and it replaces Deep Agents' own by name.
    """
    stack = list(middleware)
    for i, item in enumerate(stack):
        if middleware_name(item) == SUMMARIZATION_MIDDLEWARE_NAME:
            stack[i] = GuardedSummarizationMiddleware(item, guard)
            break
    else:
        stack.append(GuardedSummarizationMiddleware(create_summarizer(), guard))
    stack.append(GuardrailMiddleware(guard))
    return stack


def refusal_copy_stack(
    middleware: Sequence[Any],
    *,
    create_summarizer: Callable[[], AgentMiddleware],
) -> list[Any]:
    """``middleware`` with the summarizer reading refused turns as placeholders (no guard).

    Placed like ``guard_stack`` places its summarizer, so a run gets the same slot either way.
    """
    stack = list(middleware)
    for i, item in enumerate(stack):
        if middleware_name(item) == SUMMARIZATION_MIDDLEWARE_NAME:
            if not isinstance(item, RefusalCopySummarizationMiddleware):
                stack[i] = RefusalCopySummarizationMiddleware(item)
            return stack
    stack.append(RefusalCopySummarizationMiddleware(create=create_summarizer))
    return stack
