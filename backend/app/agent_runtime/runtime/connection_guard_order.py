"""Stack position of ``ConnectionGuardMiddleware``: before HITL approval (plan 11.4; F-07).

LangChain runs ``after_model`` hooks in reverse list order, and Deep Agents appends its
``HumanInTheLoopMiddleware`` to the tail of the final stack (user middleware lands ahead
of the tail). To check connections *before* anything is offered for approval, the
interactive guard takes the HITL slot by name (Deep Agents replaces a same-named entry
in place, so the guard is the last ``after_model`` entry and runs first) and the
approval step moves into the app slice as ``GuardedApprovalMiddleware`` with the same
merged policy Deep Agents would have built (``interrupt_on`` + filesystem permission
interrupts). Calls the guard already answered are never offered for approval, so an
approval can never add a second ToolMessage for the same call.

Guard and approval stay separate graph nodes: each node's ``interrupt()`` sequence is
then deterministic on resume. Subagent graphs keep Deep Agents' own HITL placement
(their guard only refuses; see ``connection_guard``).

A person's answer only reaches the node that asked. The first run of a chat split with team
members asks on the prepared graph and is answered on the ordinary one, where the guard or
the skill plan step may hold the HITL slot. That run and the runs answering it therefore
always ask on the ``GuardedApprovalMiddleware`` node (``keep_approval_step``). So does a run
nobody watches that waits for the approval inbox: its answer resumes it built like a chat.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import copy
from typing import Any, cast

from deepagents.middleware.filesystem import FilesystemMiddleware
from langchain.agents.middleware import AgentMiddleware, HumanInTheLoopMiddleware
from langchain.agents.middleware.human_in_the_loop import InterruptOnConfig
from langchain_core.messages import ToolMessage
from langchain_core.messages.tool import ToolCall

from app.agent_runtime.deepagents_private import (
    _build_interrupt_on_from_permissions,
    _merge_fs_interrupt_on,
)
from app.agent_runtime.message_ids import is_unnamed
from app.agent_runtime.runtime.connection_guard import (
    GUARD_NAME,
    ConnectionGuardMiddleware,
    _last_step,
)
from app.agent_runtime.runtime.middleware_slots import place_tool_search
from app.approvals.asked_calls import CHANGED, asked_cards, card_here
from app.approvals.guarded_arguments import argument_proof
from app.approvals.step_names import APPROVAL_NAME, HITL_SLOT
from app.exceptions import ConflictError
from app.guardrails.middleware import Guard, GuardrailMiddleware
from app.tool_gateway.approval_targets import ApprovalTarget, approval_targets
from app.tool_gateway.saved_calls import restore_call_names, resume_names


class ProtectedApprovalMiddleware(HumanInTheLoopMiddleware):
    """Preserve native HITL decisions and allocate IDs before LangGraph does.

    In a resumed run the step that stopped asks for the calls its card showed
    (``app.approvals.asked_calls``), whatever the settings of now would ask.
    """

    _asked: Mapping[str, tuple[str, ...]] | None = None
    saved_names: Mapping[str, str | None] = {}

    _targets: Mapping[str, ApprovalTarget] | None = None
    bound_tools: Mapping[str, Any] | None = None
    strict_room: bool = False
    guard: Guard | None = None
    guard_first: bool = False
    guarded_arguments: dict[str, dict[str, str]] | None = None

    async def aafter_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        message, _ = _last_step(state["messages"])
        if not message or not self.bound_tools:
            return self.after_model(state, runtime)
        if self.strict_room:
            from langgraph.config import get_config

            from app.agent_runtime.room_clock_approval import is_room_clock_tool

            clocks = [
                call
                for call in message.tool_calls
                if is_room_clock_tool(self.bound_tools.get(call["name"]))
            ]
            if len(clocks) == 1:
                namespace = (get_config().get("configurable") or {}).get("checkpoint_ns")
                await approval_targets(self.bound_tools, clocks, namespace=namespace)
            return self.after_model(state, runtime)
        step = copy(self)
        card = card_here()
        asked = card.match(message.tool_calls) if card else None
        expected_resources = {}
        if card and asked:
            by_id = {call["id"]: call for call in message.tool_calls}
            asks = [by_id[call_id] for call_id in asked]
            expected_resources = {
                call_id: card.resource_keys.get(call_id)
                for call_id in asked
                if self.saved_names.get(by_id[call_id]["name"], "") is None
            }
        else:
            asks = [call for call in message.tool_calls if call["name"] in self.interrupt_on]
        step._targets = await approval_targets(  # noqa: SLF001
            self.bound_tools,
            list(asks),
            namespace=card.namespace if card and asked else None,
            expected_resources=expected_resources,
        )
        if self.guard is not None:
            step.guarded_arguments = {}
            for call in asks:
                if call_id := call.get("id"):
                    args = call.get("args")
                    sent = await self.guard.approval_arguments(args)
                    if sent is not args:
                        step.guarded_arguments[call_id] = argument_proof(call_id, args, sent)
        return step.after_model(state, runtime)

    def bind_guard(self, middleware: Sequence[Any]) -> None:
        """Apply reviewer edits before the guard and consume only the guarded request.

        The HITL node must stay where saved graphs expect it. In a chat it can wrap
        the guard, while an unattended run can have the opposite middleware order.
        """
        gate = next((m for m in middleware if isinstance(m, GuardrailMiddleware)), None)
        if gate is None or self.strict_room:
            return
        self.guard = gate.guard
        self.guard_first = middleware.index(gate) < middleware.index(self)
        if self.guard_first:
            gate.apply_approved_edit = super().awrap_tool_call
        else:
            gate.review_guarded_call = self.review_guarded

    async def review_guarded(self, request: Any, handler: Any) -> Any:
        from app.chat_recovery.receipts import ApprovedCall, approved_call
        from app.tool_gateway.native_approval import review_native

        if request.tool_call["name"] in self.interrupt_on or asked_cards():
            decision = await review_native(request)
            if isinstance(decision, ApprovedCall):
                with approved_call(decision):
                    return await handler(request)
            if decision is not None:
                return decision
        return await handler(request)

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        if self.strict_room:
            from app.agent_runtime.room_clock_approval import is_room_clock_tool

            if not is_room_clock_tool(request.tool):
                return await super().awrap_tool_call(request, handler)
        if self.guard is not None:
            if self.guard_first:
                return await self.review_guarded(request, handler)
            return await super().awrap_tool_call(request, handler)

        async def checked(edited: Any) -> Any:
            return await self.review_guarded(edited, handler)

        return await super().awrap_tool_call(request, checked)

    def _create_action_and_config(
        self, tool_call: ToolCall, config: InterruptOnConfig, state: Any, runtime: Any
    ) -> tuple[Any, Any]:
        action, review = super()._create_action_and_config(tool_call, config, state, runtime)
        if self._targets is not None and (call_id := tool_call.get("id")):
            cast(dict, action)["tool_call_id"] = call_id
            if proof := (self.guarded_arguments or {}).get(call_id):
                cast(dict, review)["guarded_arguments"] = proof
            if target := (self._targets or {}).get(call_id):
                cast(dict, action).update(target.display())
                cast(dict, review)["approval_target"] = target.identity()
        return action, review

    @property
    def name(self) -> str:
        return HITL_SLOT

    def after_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        card = card_here() if self._asked is None else None
        if card is None:
            return super().after_model(state, runtime)
        message, _ = _last_step(state["messages"])
        asked = card.match(message.tool_calls) if message is not None else None
        if message is None or asked is None:
            raise ConflictError(
                "STALE_INTERRUPT",
                "승인 요청과 일치하는 도구 호출을 확인할 수 없습니다. 다시 요청해 주세요.",
            )
        shown = {
            call["name"]: asked[call["id"]] for call in message.tool_calls if call["id"] in asked
        }
        step = copy(self)
        step._asked = asked  # noqa: SLF001 - a copy of this same step
        step.interrupt_on = {
            **self.interrupt_on,
            **{
                name: cast(
                    InterruptOnConfig,
                    {**self.interrupt_on.get(name, {}), "allowed_decisions": list(allowed)},
                )
                for name, allowed in shown.items()
            },
        }
        late = [
            call
            for call in message.tool_calls
            if call["id"] not in asked
            and (
                config := self.interrupt_on.get(self.saved_names.get(call["name"]) or call["name"])
            )
            is not None
            and self._should_interrupt(call, config, state, runtime)
        ]
        update = step.after_model(state, runtime) or {}
        refused = [
            ToolMessage(CHANGED, tool_call_id=call["id"], name=call["name"], status="error")
            for call in late
        ]
        update["messages"] = [*update.get("messages", []), *refused]
        restore_call_names(update, self.saved_names, verified=self._targets or ())
        return update

    def _should_interrupt(
        self, tool_call: ToolCall, config: InterruptOnConfig, state: Any, runtime: Any
    ) -> bool:
        if self._asked is not None:
            return tool_call.get("id") in self._asked
        return super()._should_interrupt(tool_call, config, state, runtime)

    @staticmethod
    def _process_decision(
        decision: Any, tool_call: ToolCall, config: InterruptOnConfig
    ) -> tuple[ToolCall | None, ToolMessage | None]:
        from app.conversation_gate.runtime_ids import new_model_call_id

        call, reply = HumanInTheLoopMiddleware._process_decision(  # noqa: SLF001
            decision, tool_call, config
        )
        if reply is not None and is_unnamed(reply.id):
            reply.id = str(new_model_call_id())
        return call, reply


def protect_web_approval(
    middleware: list[Any],
    interrupt_on: dict[str, Any] | bool | None,
    permissions: list[Any] | None,
    backend: Any,
) -> None:
    if any(item.name == HITL_SLOT for item in middleware):
        return
    merged = _merge_fs_interrupt_on(
        _build_interrupt_on_from_permissions(permissions or [], backend),
        interrupt_on if isinstance(interrupt_on, dict) else None,
    )
    if merged:
        middleware.append(ProtectedApprovalMiddleware(interrupt_on=merged))


def protect_child_approval(
    spec: dict[str, Any], parent: dict[str, Any] | bool | None, backend: Any
) -> dict[str, Any]:
    """The child's approval step with IDs that the privacy check never takes for a number.

    Deep Agents adds its own step last from ``interrupt_on``, so this one goes last instead.
    A child whose file rules ask as well keeps the step of Deep Agents: it adds them itself.
    """
    asks = spec.get("interrupt_on", parent)
    if not isinstance(asks, dict) or _build_interrupt_on_from_permissions(
        spec.get("permissions") or [], backend
    ):
        return spec
    step = [ProtectedApprovalMiddleware(interrupt_on=asks)] if asks else []
    return {**spec, "interrupt_on": None, "middleware": [*(spec.get("middleware") or []), *step]}


class GuardedApprovalMiddleware(ProtectedApprovalMiddleware):
    """Deep Agents' approval step, run after ``ConnectionGuardMiddleware``."""

    @property
    def name(self) -> str:
        return APPROVAL_NAME

    def _should_interrupt(
        self, tool_call: ToolCall, config: InterruptOnConfig, state: Any, runtime: Any
    ) -> bool:
        _, answered = _last_step(state["messages"])
        if tool_call.get("id") in {message.tool_call_id for message in answered}:
            return False
        return super()._should_interrupt(tool_call, config, state, runtime)


class ApprovalStepSlot(AgentMiddleware[Any, Any, Any]):
    """Holds the HITL slot so Deep Agents does not add a second approval step."""

    @property
    def name(self) -> str:
        return HITL_SLOT


class EarlierApprovalStep(ApprovalStepSlot):
    """The slot as a node of its own, for a run that an earlier version paused on it.

    That run goes on to the approval step and asks there. Without the node LangGraph would
    find nothing to resume and end the run without the call.
    """

    async def aafter_model(self, state: Any, runtime: Any) -> None:
        return None


def keep_approval_step(
    middleware: Sequence[Any],
    interrupt_on: dict[str, Any] | bool | None,
    permissions: Sequence[Any] | None,
    *,
    slot: type[ApprovalStepSlot] = ApprovalStepSlot,
) -> list[Any]:
    """``middleware`` asking on the ``APPROVAL_NAME`` node whatever else the run installs.

    A stack that already asks there (connection guard, skill plan) is returned as it is.
    """
    if any(item.name == APPROVAL_NAME for item in middleware):
        return list(middleware)
    step = next((m for m in middleware if isinstance(m, ProtectedApprovalMiddleware)), None)
    asks: Any = _merged(interrupt_on, permissions) if step is None else step.interrupt_on
    if not asks:
        return list(middleware)
    rest = [item for item in middleware if item is not step]
    return [*rest, GuardedApprovalMiddleware(interrupt_on=asks), slot()]


def with_saved_names(middleware: list[Any], tools: Sequence[Any]) -> list[Any]:
    if not asked_cards() or not (names := resume_names(tools)):
        return middleware
    result = []
    for item in middleware:
        if isinstance(item, ProtectedApprovalMiddleware):
            item = copy(item)
            item.saved_names = names
        result.append(item)
    return result


def hold_asked_step(
    middleware: Sequence[Any],
    interrupt_on: dict[str, Any] | bool | None,
    permissions: Sequence[Any] | None,
    backend: Any = None,
) -> list[Any]:
    """``middleware`` with the approval step the resumed run's card waits on.

    LangGraph hands an answer only to the node that asked. A setting relaxed since then can
    leave nothing to ask, and the step (and the answer, a rejection too) would be gone.
    """
    card = next((card for card in asked_cards() if card.root), None)
    kept = list(middleware)
    if card is None or any(isinstance(m, ProtectedApprovalMiddleware) for m in kept):
        return kept
    explicit = interrupt_on if isinstance(interrupt_on, dict) else None
    rules = _build_interrupt_on_from_permissions(list(permissions or []), backend)
    asks: Any = _merge_fs_interrupt_on(rules, explicit) or {}
    if card.name == HITL_SLOT:
        kept = [m for m in kept if m.name != HITL_SLOT]
        return [*kept, ProtectedApprovalMiddleware(interrupt_on=asks)]
    if any(m.name == HITL_SLOT for m in kept):
        return [*kept[:-1], GuardedApprovalMiddleware(interrupt_on=asks), kept[-1]]
    return [*kept, GuardedApprovalMiddleware(interrupt_on=asks), ApprovalStepSlot()]


def hold_asked_child(
    spec: dict[str, Any], parent: dict[str, Any] | bool | None = None
) -> dict[str, Any]:
    """The child agent ``spec`` with the approval step its card waits on (``hold_asked_step``).

    Deep Agents adds a child's step from ``interrupt_on``, only when that asks for something,
    so the step goes last in its place. Moldy gives no child a file rule that asks
    (``permissions`` with ``mode="interrupt"``), which Deep Agents would add itself.
    """
    card = next(
        (c for c in asked_cards() if not c.root and c.agent in (None, spec.get("name"))), None
    )
    kept = list(spec.get("middleware") or ())
    if card is None:
        return spec
    tools = spec.get("tools") or []
    if any(isinstance(m, ProtectedApprovalMiddleware) for m in kept):
        return {**spec, "middleware": with_saved_names(kept, tools)}
    asks = spec.get("interrupt_on", parent)
    step = GuardedApprovalMiddleware if card.name == APPROVAL_NAME else ProtectedApprovalMiddleware
    return {
        **spec,
        "interrupt_on": None,
        "middleware": with_saved_names(
            [*kept, step(interrupt_on=asks if isinstance(asks, dict) else {})], tools
        ),
    }


def with_question(tools: Sequence[Any], interrupt_on: dict[str, Any] | bool | None) -> Any:
    """``interrupt_on`` still asking ``ask_user`` in the approval step, as the split run did.

    The tool approval settings leave a read-only tool out, and ``ask_user`` then asks from
    the tool itself: a question asked together with an approval would lose its answer.
    """
    if not isinstance(interrupt_on, dict) or not any(
        getattr(tool, "name", None) == "ask_user" for tool in tools
    ):
        return interrupt_on
    return {"ask_user": {"allowed_decisions": ["respond"]}, **interrupt_on}


def _interactive_guard(middleware: Sequence[Any]) -> ConnectionGuardMiddleware | None:
    guard = next((m for m in middleware if isinstance(m, ConnectionGuardMiddleware)), None)
    return guard if guard is not None and guard.policy.interactive else None


def _merged(
    interrupt_on: dict[str, Any] | bool | None, permissions: Sequence[Any] | None
) -> dict[str, Any] | None:
    explicit = interrupt_on if isinstance(interrupt_on, dict) else None
    return _merge_fs_interrupt_on(
        _build_interrupt_on_from_permissions(list(permissions or [])), explicit
    )


def order_connection_guard[T](
    middleware: T,
    *,
    interrupt_on: dict[str, Any] | bool | None,
    permissions: Sequence[Any] | None,
) -> T | list[Any]:
    """``middleware`` with the interactive guard placed ahead of the approval step.

    Without an interactive guard the very same object is returned (no copy).
    """

    if not isinstance(middleware, list | tuple):
        return middleware
    guard = _interactive_guard(middleware)
    if guard is None:
        return middleware
    merged = _merged(interrupt_on, permissions)
    if merged is None:
        return middleware
    guard.take_slot(HITL_SLOT)
    rest = [m for m in middleware if m is not guard]
    return [*rest, GuardedApprovalMiddleware(interrupt_on=merged), guard]


def settle_connection_guard_approval[T](
    middleware: T,
    *,
    interrupt_on: dict[str, Any] | bool | None,
    permissions: Sequence[Any] | None,
) -> T | list[Any]:
    """Rebuild the guarded approval step from the run's *final* approval policy.

    ``order_connection_guard`` runs before company tool risk, tool approval modes,
    guardrail approval rules and unattended mode rewrite ``interrupt_on``. Because the
    guard holds the HITL slot, Deep Agents' own approval step (built from the final
    policy) never runs, so the guarded step must carry that final policy. It keeps its
    stack position. Every step in between only appends or replaces in place.
    """
    if not isinstance(middleware, list | tuple):
        return middleware
    guard = _interactive_guard(middleware)
    if guard is None:
        return middleware
    merged = _merged(interrupt_on, permissions)
    index = next(
        (i for i, m in enumerate(middleware) if isinstance(m, GuardedApprovalMiddleware)), None
    )
    if index is None:
        if merged is None:
            return middleware
        guard.take_slot(HITL_SLOT)
        at = list(middleware).index(guard)
        return [*middleware[:at], GuardedApprovalMiddleware(interrupt_on=merged), *middleware[at:]]
    if merged is None:
        guard.take_slot(GUARD_NAME)
        return [m for i, m in enumerate(middleware) if i != index]
    settled = list(middleware)
    settled[index] = GuardedApprovalMiddleware(interrupt_on=merged)
    return settled


__all__ = [
    "place_tool_search",
    "APPROVAL_NAME",
    "EarlierApprovalStep",
    "GuardedApprovalMiddleware",
    "HITL_SLOT",
    "hold_asked_child",
    "hold_asked_step",
    "keep_approval_step",
    "order_connection_guard",
    "protect_web_approval",
    "settle_connection_guard_approval",
    "with_question",
    "with_saved_names",
    "bind_approval_tools",
    "bind_child_approval",
]


def bind_approval_tools(
    middleware: Sequence[Any], tools: Sequence[Any] | None, *, strict_room: bool = False
) -> None:
    actual = {tool.name: tool for tool in tools or [] if getattr(tool, "name", None)}
    for item in middleware:
        if isinstance(item, FilesystemMiddleware):
            for tool in item.tools:
                actual.setdefault(tool.name, tool)
    for step in middleware:
        if isinstance(step, ProtectedApprovalMiddleware):
            step.strict_room = strict_room
            step.bind_guard(middleware)
            step.bound_tools = {
                **actual,
                **{
                    old: actual[current]
                    for old, current in step.saved_names.items()
                    if current and current in actual
                },
            }


def bind_child_approval(
    spec: dict[str, Any], parent: dict[str, Any] | bool | None, backend: Any
) -> dict[str, Any]:
    child = hold_asked_child(spec, parent)
    middleware = child.get("middleware") or []
    if not any(isinstance(item, ProtectedApprovalMiddleware) for item in middleware):
        child = protect_child_approval(child, parent, backend)
    bind_approval_tools(child.get("middleware") or [], child.get("tools"))
    return child
