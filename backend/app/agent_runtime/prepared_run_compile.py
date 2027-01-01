"""Installed-compiler assembly for prepared leases (parent Task 10, internal I15).

Children are compiled bottom-up through the frozen I12 constructors: each
child's installed-parity stack (``prepared_child_spec``) receives the app head
``[PreparedTaskDispatchMiddleware?, LeaseBoundToolMiddleware?]`` so the prepared
interceptor is the first app tool-call wrapper and the generic leaf guard sits
immediately after it, ahead of the child's own custom middleware and the stock
``SubAgentMiddleware`` tail. The head ends with the root's ``EmptyContentRetryMiddleware``,
so a child never runs a cut tool call either. Every response-format variant is compiled. The
root is compiled through ``build_agent_impl`` with only compiled base children
(including ``general-purpose``), so installed Deep Agents supplies exactly one
stock ``task`` schema. A *probe* pass (guards absent, placeholder child
runnables, admission refused) reports the effective tool surface the census
needs before the lease token can be bound; the final pass must reproduce it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from functools import partial
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from deepagents import create_deep_agent
from deepagents.middleware.subagents import SubAgentMiddleware
from langchain.agents.middleware import AgentMiddleware
from langchain_core.runnables import RunnableLambda

from app.agent_runtime.deep_agent_factory import (
    DeepAgentFactoryBindings,
    build_agent_impl,
    protect_child,
)
from app.agent_runtime.lease_dispatch_permit import DispatchDeniedError
from app.agent_runtime.prepared_child_launch import ChildLaunchReservation
from app.agent_runtime.prepared_child_stack import prepared_child_spec
from app.agent_runtime.prepared_subagent_catalog import ROOT_PATH, PreparedChildCatalog
from app.agent_runtime.prepared_task_middleware import (
    ChildLaunchAdmission,
    PreparedTaskDispatchMiddleware,
    RunnableKey,
    compiled_subagent_entries,
)
from app.agent_runtime.prepared_task_tool_handler import PreparedStateProjector
from app.agent_runtime.private_chat_summarization import private_chat_summarizer
from app.agent_runtime.runtime.connection_guard_order import bind_child_approval
from app.agent_runtime.runtime.reliability import EmptyContentRetryMiddleware
from app.agent_runtime.runtime.repeated_steps import RepeatedStepsGuard
from app.agent_runtime.runtime.tool_result_boundary import boundary_innermost
from app.agent_runtime.summarization_defaults import create_summarization_middleware
from app.conversation_gate.model_middleware import chat_model_build, irreversible_guard
from app.guardrails.middleware import Guard, guard_stack, refusal_copy_stack
from app.guardrails.tool_risk import ToolRiskPolicy, apply_to_agent
from app.llm_gateway.attempts import UNUSABLE_ANSWER_RETRIES

if TYPE_CHECKING:
    from app.agent_runtime.delegated_child_control import ChildTaskLifecycle
    from app.authz.room_execution_context import RoomExecutionContext
    from app.conversation_gate.policy import GatePolicy


type Middleware = AgentMiddleware[Any, Any, Any]
type AdmissionFactory = Callable[[], ChildLaunchAdmission]


class PreparedCompileError(RuntimeError):
    def __init__(self, code: str, subject: str = "") -> None:
        super().__init__(f"{code}:{subject}" if subject else code)
        self.code = code
        self.subject = subject


class _RefusedAdmission:
    async def reserve_child_launch(self, **_kwargs: str) -> ChildLaunchReservation:
        raise DispatchDeniedError("probe_graph_not_dispatchable")


def refused_admission() -> ChildLaunchAdmission:
    return _RefusedAdmission()


def _placeholder(_spec: dict[str, Any], *, response_format: Any = None) -> Any:
    async def run(_state: dict[str, Any]) -> dict[str, Any]:
        raise DispatchDeniedError("probe_graph_not_dispatchable")

    del response_format
    return RunnableLambda(run, name="prepared-probe-child")


def spec_tool_names(spec: Mapping[str, Any]) -> tuple[str, ...]:
    """Tool names the installed ``create_agent`` puts in this child's ToolNode."""

    names = [str(getattr(tool, "name", "")) for tool in spec.get("tools") or ()]
    for middleware in spec.get("middleware") or ():
        names.extend(str(getattr(tool, "name", "")) for tool in getattr(middleware, "tools", ()))
    return tuple(sorted(names))


def runnable_tool_names(runnable: Any) -> tuple[str, ...]:
    """Tool names of a compiled child graph's ToolNode; opaque runnables fail closed."""

    nodes = getattr(runnable, "nodes", None)
    if not isinstance(nodes, Mapping):
        raise PreparedCompileError("child_runnable_unverifiable")
    node = nodes.get("tools")
    return () if node is None else tuple(sorted(node.bound.tools_by_name))


def compile_children(
    catalog: PreparedChildCatalog,
    *,
    backend: Any,
    projector: PreparedStateProjector,
    admission_factory: AdmissionFactory,
    guards: Mapping[str, Middleware] | None,
    usage_guard: Middleware | None = None,
    compile_child: Callable[..., Any] | None,
    interrupt_on: dict[str, Any] | None,
    skills: list[str] | None,
    parent_middleware: Sequence[Middleware],
    model_middleware: Mapping[str, Sequence[Middleware]] | None = None,
    guard: Guard | None = None,
    tool_risk: ToolRiskPolicy | None = None,
    private_summary_history: bool = False,
    child_controls: Mapping[str, ChildTaskLifecycle] | None = None,
    conversation_gate: GatePolicy | None = None,
) -> tuple[Mapping[RunnableKey, Any], Mapping[str, tuple[str, ...]]]:
    """Compile every ``(child_id, variant)`` bottom-up; ``None`` compiler means probe."""

    compiler = compile_child or _placeholder
    by_depth = sorted(catalog.children.values(), key=lambda c: c.child_id.count("/"))
    inherited: dict[str, Any] = {ROOT_PATH: interrupt_on}
    for child in by_depth:
        inherited[child.child_id] = child.spec.get("interrupt_on", inherited[child.parent_path])
    runnables: dict[RunnableKey, Any] = {}
    surfaces: dict[str, tuple[str, ...]] = {}
    for child in reversed(by_depth):
        head: list[Middleware] = []
        tail: list[Middleware] = []
        if child_controls and child.child_id in child_controls:
            head.append(child_controls[child.child_id].middleware())
        if child.children:
            head.append(
                PreparedTaskDispatchMiddleware(
                    catalog=catalog,
                    parent_path=child.child_id,
                    runnables=runnables,
                    projector=projector,
                    admission_factory=admission_factory,
                    child_controls=child_controls,
                )
            )
            entries = compiled_subagent_entries(catalog, runnables, child.child_id)
            tail.append(SubAgentMiddleware(backend=backend, subagents=entries))
        if guards is not None:
            from app.agent_runtime.lease_bound_tool import LeaseBoundToolMiddleware

            leaf = guards[child.child_id]
            head.append(leaf)
            if isinstance(leaf, LeaseBoundToolMiddleware) and (
                (child_controls and child.child_id in child_controls)
                or child.name == "temporary-researcher"
            ):
                head.extend(leaf.team_inputs())
        if usage_guard is not None:
            head.append(usage_guard)
        head.append(RepeatedStepsGuard())
        path = ROOT_PATH if child.origin == "general_purpose" else child.child_id
        if model_middleware and path in model_middleware:
            head.extend(model_middleware[path])
        else:
            head.append(EmptyContentRetryMiddleware(max_retries=UNUSABLE_ANSWER_RETRIES))
        spec = prepared_child_spec(
            child,
            backend=backend,
            interrupt_on=inherited[child.parent_path],
            skills=skills,
            parent_middleware=parent_middleware,
            private_summary_history=private_summary_history,
            head=head,
            tail=tail,
        )
        spec = _guarded_child(
            spec, guard=guard, tool_risk=tool_risk, backend=backend, gate=conversation_gate
        )
        surfaces[child.child_id] = spec_tool_names(spec)
        for variant in child.variants:
            runnables[(child.child_id, variant)] = compiler(
                spec, response_format=child.variant_values[variant]
            )
    return MappingProxyType(runnables), MappingProxyType(surfaces)


def _guarded_child(
    spec: dict[str, Any],
    *,
    guard: Guard | None,
    tool_risk: ToolRiskPolicy | None,
    backend: Any,
    gate: GatePolicy | None = None,
) -> dict[str, Any]:
    """The child's tool risk actions, guardrail and privacy checks, as on the default path.

    Tool risk changes the child's tools, so both the probe and the final pass apply it;
    the guardrail does not change the tool surface and is installed in the final pass.
    """
    if tool_risk is not None:
        [spec] = apply_to_agent(
            tool_risk, tools=[], interrupt_on=None, middleware=[], subagents=[spec]
        ).subagents
    if guard is not None and gate is not None and gate.mode == "enforce" and gate.prohibit_original:
        guard = irreversible_guard(guard)
    stack = partial(guard_stack, guard=guard) if guard is not None else refusal_copy_stack
    model = spec["model"]
    spec = {
        **spec,
        "middleware": stack(
            spec.get("middleware") or [],
            create_summarizer=lambda: create_summarization_middleware(model, backend),
        ),
    }
    from app.agent_runtime.middleware_registry import with_tool_search

    if gate is not None and gate.surface == "web_chat" and gate.text_only_model:
        spec = protect_child(spec, gate, guard, None, backend)
    spec = bind_child_approval(spec, None, backend)
    middleware = with_tool_search(
        model, spec.get("tools") or [], list(spec.get("middleware") or [])
    )
    return {**spec, "middleware": boundary_innermost(middleware)}


def _as_is(middleware: Sequence[Any] | None, **_kwargs: Any) -> list[Any]:
    return list(middleware or ())


def _never_normalize(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
    raise PreparedCompileError("stock_subagent_normalization_forbidden")


def compile_root(
    *,
    model: Any,
    tools: Sequence[Any],
    system_prompt: str,
    catalog: PreparedChildCatalog,
    runnables: Mapping[RunnableKey, Any],
    projector: PreparedStateProjector,
    admission_factory: AdmissionFactory,
    app_middleware: Sequence[Middleware],
    backend: Any,
    checkpointer: Any,
    interrupt_on: dict[str, Any] | None,
    skills: list[str] | None,
    memory: list[str] | None,
    guard: Guard | None = None,
    conversation_gate: GatePolicy | None = None,
    room: RoomExecutionContext | None = None,
    tool_risk: ToolRiskPolicy | None = None,
    private_summary_history: bool = False,
    child_controls: Mapping[str, ChildTaskLifecycle] | None = None,
    approval_step: bool = False,
) -> Any:
    """Compile the root with ``[interceptor, *app_middleware]`` as the app slice."""

    interceptor = PreparedTaskDispatchMiddleware(
        catalog=catalog,
        parent_path=ROOT_PATH,
        runnables=runnables,
        projector=projector,
        admission_factory=admission_factory,
        child_controls=child_controls,
    )
    bindings = DeepAgentFactoryBindings(
        create_deep_agent=create_deep_agent,
        with_compatibility=_as_is,
        normalize_subagents=_never_normalize,
    )
    with chat_model_build(conversation_gate, room=room):
        return build_agent_impl(
            model,
            list(tools),
            system_prompt,
            middleware=(
                [*app_middleware, private_chat_summarizer(model, backend)]
                if private_summary_history
                else list(app_middleware)
            ),
            interrupt_on=interrupt_on,
            checkpointer=checkpointer,
            backend=backend,
            skills=skills,
            memory=memory,
            subagents=compiled_subagent_entries(catalog, runnables),  # type: ignore[arg-type]
            bindings=bindings,
            prepared_task_middleware=interceptor,
            guard=guard,
            tool_risk=tool_risk,
            approval_step=approval_step,
        )
