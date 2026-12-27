"""Per-participant pieces of prepared-run materialization (parent Task 10, I15).

Participants are ``root`` and every prepared child path. Each participant with
its own ``LeaseModelSpec`` receives one lease-owned model whose send guard is
late-bound to the authority lease; children without one inherit the nearest
ancestor's model. The census closes each participant's effective surface and
the digest covers identity, versions, snapshot/catalog/MCP/census digests,
participant-qualified tool classes, checkpoint lineage, secret references and
every descriptor ID — never secret values or snapshot content.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from langchain_core.language_models import BaseChatModel

from app.agent_runtime.lease_bound_model import LeaseSendGuard
from app.agent_runtime.lease_dispatch_permit import SessionFactory
from app.agent_runtime.lease_google_transport import redact_base_url
from app.agent_runtime.lease_model_factory import LeaseModelSpec
from app.agent_runtime.prepared_child_controls import child_control_descriptor
from app.agent_runtime.prepared_child_launch import child_launch_descriptors
from app.agent_runtime.prepared_mcp_resources import PreparedMcpResources
from app.agent_runtime.prepared_run_compile import PreparedCompileError
from app.agent_runtime.prepared_run_digest import (
    PreparedRunDigestMaterial,
    compute_prepared_run_digest,
)
from app.agent_runtime.prepared_run_inputs import ModelFactory, PreparationInputs
from app.agent_runtime.prepared_run_support import (
    LateBoundAuthority,
    OnceCloser,
    participant_census,
    provider_descriptor_id,
    unbound_lease,
)
from app.agent_runtime.prepared_subagent_catalog import (
    ROOT_PATH,
    PreparedChildCatalog,
    PreparedChildPolicy,
    model_identity,
)
from app.agent_runtime.room_credentials import room_actor_digests
from app.agent_runtime.runtime.gateway_chat import apply_catalog_profile, chat_guard
from app.agent_runtime.runtime.interrupts import under_run_names
from app.agent_runtime.runtime.reliability import gateway_reliability
from app.agent_runtime.runtime_config import PreparedRunBinding
from app.agent_runtime.runtime_effective_capabilities import (
    EffectiveCapabilityCensus,
    ProviderOrigin,
    lease_descriptor_ids,
)
from app.agent_runtime.tool_access_policy import ToolOrigin
from app.config import settings
from app.llm_gateway.contracts import CallSpec
from app.llm_gateway.gates import LeasePermit
from app.llm_gateway.ledger import PostgresLedger
from app.llm_gateway.middleware import RouteFallbackMiddleware
from app.tools.risk import interrupt_policy_for_tool


def mcp_interrupt_on(inputs: PreparationInputs, mcp: PreparedMcpResources) -> dict[str, Any] | None:
    """``interrupt_on`` plus required MCP approvals (an explicit ``False`` cannot disable).

    The MCP tools join after ``inputs.interrupt_on`` was built: an ask saved under a tool's
    key or its name reaches the name the lease gave it (``srv_…_<tool>`` when two servers list
    the same name). Only the saved entries are mapped: the rest of ``interrupt_on`` (Deep
    Agents' ``edit_file`` or ``execute`` default, Moldy's ``ask_user``) is for the run's own
    tool of that name, never an ask for an MCP tool listed under it.
    """

    if not inputs.mcp_interrupts:
        return inputs.interrupt_on
    policy = dict(inputs.interrupt_on or {})
    saved = under_run_names(inputs.saved_interrupt_on, [item.tool for item in mcp.tools])
    for item in mcp.tools:
        if saved.get(item.tool.name):
            policy[item.tool.name] = saved[item.tool.name]
    for item in mcp.tools:
        for name, config in interrupt_policy_for_tool(item.tool).items():
            if policy.get(name, False) is False:
                policy[name] = config
    return policy or None


def _policy_digest(policy: Mapping[str, Any] | None) -> str:
    encoded = json.dumps(policy or {}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


def model_specs(inputs: PreparationInputs) -> dict[str, LeaseModelSpec]:
    specs = {ROOT_PATH: inputs.model}

    def walk(children: Sequence[Mapping[str, Any]], parent: str) -> None:
        for child in children:
            path = f"{parent}/{child.get('name')}"
            model = child.get("model")
            if model is not None:
                if not isinstance(model, LeaseModelSpec):
                    raise PreparedCompileError("child_model_not_lease_spec", path)
                specs[path] = model
            walk(child.get("subagents", ()), path)

    walk(inputs.subagents, ROOT_PATH)
    return specs


def _candidates(spec: LeaseModelSpec) -> tuple[LeaseModelSpec, ...]:
    return (spec, *(spec.gateway.fallbacks if spec.gateway else ()))


def providers(path: str, specs: Mapping[str, LeaseModelSpec]) -> tuple[ProviderOrigin, ...]:
    spec = specs.get(path)
    if spec is None:
        return ()
    return tuple(
        ProviderOrigin("primary" if i == 0 else f"fallback:{i - 1}", item.provider, item.model_name)
        for i, item in enumerate(_candidates(spec))
    )


def _gateway_guard(
    spec: LeaseModelSpec, guard: LeaseSendGuard, authority: LateBoundAuthority | None = None
) -> LeaseSendGuard:
    gateway = spec.gateway
    if gateway is None:
        return guard
    binding = guard.lease.binding
    call = CallSpec(
        gateway.purpose,
        binding.tenant_id,
        binding.org_id,
        binding.user_id,
        agent_id=binding.agent_id,
        run_id=binding.run_id,
        max_output_tokens=spec.params.get("max_tokens"),
    )
    bound = chat_guard(
        call,
        gateway.route,
        limits=gateway.limits,
        ledger=PostgresLedger(
            maker=guard.session_factory,
            limits=settings.llm_gateway_reserve,
            prepared=lambda: authority.lease if authority is not None else guard.lease,
        ),
        permit_opener=LeasePermit(guard.permit_opener),
    )
    return replace(
        bound,
        lease=guard.lease,
        descriptor_id=guard.descriptor_id,
        allowed_descriptors=guard.allowed_descriptors,
        session_factory=guard.session_factory,
    )


def build_lease_models(
    specs: Mapping[str, LeaseModelSpec],
    *,
    binding: PreparedRunBinding,
    authority: LateBoundAuthority,
    session_factory: SessionFactory,
    factory: ModelFactory,
    closers: OnceCloser,
) -> dict[str, list[BaseChatModel]]:
    models: dict[str, list[BaseChatModel]] = {}
    for path, primary in specs.items():
        models[path] = []
        for spec, origin in zip(_candidates(primary), providers(path, specs), strict=True):
            guard = LeaseSendGuard(
                lease=unbound_lease(binding),
                descriptor_id=provider_descriptor_id(path, origin),
                allowed_descriptors=frozenset(),
                session_factory=session_factory,
                permit_opener=authority.open,
            )
            owned = factory(spec, _gateway_guard(spec, guard, authority))
            closers.add(owned.aclose)
            model = owned.model
            if spec.gateway is not None:
                apply_catalog_profile(model, spec.gateway.catalog)
                metadata = {"moldy_model_provider": spec.provider}
                if binding.room_context is not None and spec.gateway.route.model_id is not None:
                    metadata["moldy_room_model_id"] = str(spec.gateway.route.model_id)
                model.metadata = {**(model.metadata or {}), **metadata}
                object.__setattr__(model, "_moldy_candidate_index", len(models[path]))
                object.__setattr__(model, "_moldy_refusal_endpoint", spec.base_url)
            models[path].append(model)
    return models


def _already_bound(model: BaseChatModel) -> BaseChatModel:
    """A prepared resend must reuse the exact client in the authorized lease."""
    return model


def model_middleware(
    specs: Mapping[str, LeaseModelSpec], models: Mapping[str, list[BaseChatModel]]
) -> dict[str, list[Any]]:
    stacks: dict[str, list[Any]] = {}
    for path, spec in specs.items():
        if spec.gateway is None:
            continue
        stack = gateway_reliability(models[path], spec.gateway.limits)
        for item in stack:
            if isinstance(item, RouteFallbackMiddleware) and spec.gateway.on_resend is not None:
                item.retry = spec.gateway.refusal
                item.on_resend = spec.gateway.on_resend
                item.single_send_model = _already_bound
        stacks[path] = [
            item
            for item in stack
            if spec.gateway.fallbacks or not isinstance(item, RouteFallbackMiddleware)
        ]
    return stacks


def _owner(path: str, models: Mapping[str, list[BaseChatModel]]) -> str:
    while path not in models:
        path = path.rpartition("/")[0]
    return path


def child_policy(
    inputs: PreparationInputs, models: Mapping[str, list[BaseChatModel]]
) -> dict[str, PreparedChildPolicy]:
    return {
        path: PreparedChildPolicy(model_identity(models[_owner(path, models)][0]), allowed)
        for path, allowed in inputs.child_tools.items()
    }


def with_models(
    children: Sequence[Mapping[str, Any]], parent: str, models: Mapping[str, list[BaseChatModel]]
) -> list[dict[str, Any]]:
    resolved = []
    for child in children:
        path = f"{parent}/{child.get('name')}"
        spec = dict(child)
        if path in models:
            spec["model"] = models[path][0]
        if "subagents" in spec:
            spec["subagents"] = with_models(spec["subagents"], path, models)
        resolved.append(spec)
    return resolved


def build_censuses(
    surfaces: Mapping[str, Sequence[str]],
    *,
    inputs: PreparationInputs,
    catalog: PreparedChildCatalog,
    origins: Sequence[ToolOrigin],
    backend: Any,
    specs: Mapping[str, LeaseModelSpec],
) -> dict[str, EffectiveCapabilityCensus]:
    def middleware(path: str) -> tuple[Any, ...]:
        if path == ROOT_PATH:
            return (*inputs.custom_middleware, *inputs.root_middleware)
        return tuple(catalog.children[path].spec.get("middleware", ()))

    return {
        path: participant_census(
            path,
            surface=surface,
            origins=origins,
            middleware=middleware(path),
            backend=backend,
            providers=providers(path, specs),
            preloaded=inputs.preloaded_resources,
        )
        for path, surface in surfaces.items()
    }


def _route_digests(inputs: PreparationInputs) -> dict[str, str]:
    """Pin added candidates without changing the identity of a saved single-model run."""
    digests = {}
    for path, primary in model_specs(inputs).items():
        if primary.gateway is None or (
            not primary.gateway.fallbacks and primary.gateway.route.registration_id is None
        ):
            continue
        for i, spec in enumerate(_candidates(primary)):
            gateway = spec.gateway
            if gateway is None:
                raise PreparedCompileError("unbound_lease_route", path)
            route = gateway.route
            registration = (
                {"route_id": route.registration_id, "route_version": route.registration_version}
                if route.registration_id is not None
                else {}
            )
            digests[f"model:{path}:{i}"] = _policy_digest(
                {
                    "model": route.model_id,
                    "address": redact_base_url(route.base_url),
                    "credential": route.credential_id,
                    "version": gateway.credential_version,
                    **registration,
                    "limits": gateway.limits,
                    "profile": gateway.catalog,
                    "resend": [gateway.refusal.mode, sorted(gateway.refusal.providers)],
                }
            )
    return digests


def lease_digest(
    binding: PreparedRunBinding,
    *,
    inputs: PreparationInputs,
    catalog: PreparedChildCatalog,
    mcp: PreparedMcpResources,
    censuses: Mapping[str, EffectiveCapabilityCensus],
    seed_checkpoint_id: str | None,
) -> tuple[str, frozenset[str], dict[str, str]]:
    """Return ``(digest, descriptor_ids, tool_access)`` for the lease."""

    descriptor_ids = (
        lease_descriptor_ids(censuses.values())
        | child_launch_descriptors(catalog)
        | frozenset(
            child_control_descriptor(path, agent_id)
            for path, agent_id in inputs.child_task_agents.items()
        )
    )
    tool_access = {k: v for c in censuses.values() for k, v in c.tool_access().items()}
    material = PreparedRunDigestMaterial(
        binding=binding,
        versions=inputs.versions,
        snapshot_digests={
            **inputs.snapshot_catalog.digests(),
            **_route_digests(inputs),
            **room_actor_digests(inputs.room_actor_policies),
            "child_catalog": catalog.digest,
            "mcp": mcp.digest,
            "interrupt_on": _policy_digest(mcp_interrupt_on(inputs, mcp)),
            **{f"census:{path}": census.digest() for path, census in censuses.items()},
        },
        tool_access=tool_access,
        checkpoint_lineage=(inputs.thread_id, "", seed_checkpoint_id),
        secret_reference_ids=(
            *inputs.secret_reference_ids,
            *(ref for item in mcp.tools for ref in item.secret_reference_ids),
        ),
        descriptor_ids=descriptor_ids,
    )
    return compute_prepared_run_digest(material), descriptor_ids, tool_access
