"""Lease-support policy for prepared-run inputs (parent Task 10, I16-I20 foundation).

The prepared adapter converts the legacy ``AgentConfig`` preparation into
``PreparationInputs``. Anything the lease cannot carry faithfully fails before
the materialization marker with a typed ``prepared_run_unsupported:<reason>``
instead of being dropped: non-standard runtime profiles, unbound fallback chains,
providers without a lease-owned single-send adapter, a missing LLM key,
configured (non-deepagents-builtin) middleware that runs, provider auto-middleware (e.g.
OpenAI moderation performs its own unleased send), legacy-policy skills (they
need ``execute_in_skill``), memory write tools (live control-plane writes,
checked for the root and every child), ``recursion_limit`` (the frozen lease
config does not carry it). Shared agent memos are read-only on both paths.
``attachment_input``: a
conversation with chat attachments needs the attachment-input middleware, which
reads the upload rows and files per model call; the lease does not carry them.
``guardrail_policy``: a run whose guardrail rules ask for approval before a tool runs; those
rules are ``interrupt_on`` predicates, which frozen inputs cannot hold. Other rules and tool
risk actions are compiled into the lease (``prepared_run_compile``). ``tool_approval``: the
agent's tool approval settings or a conversation grant lift or condition an approval
(approval-modes-plan), applied at assembly. ``unattended_approval``: a
run nobody watches (schedule, Agent API) with a call that needs approval; that call waits for
the approval inbox or answers BLOCKED (``app/approvals/unattended.py``), which the lease does
not carry.

With chat_lease enabled, freeze all permitted candidates (including model_retry)
in the lease. Each actual send reopens the lease authority. When disabled, only
the original single-model lease is available.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from app.agent_runtime.lease_model_factory import SUPPORTED_PROVIDERS, LeaseModelSpec, PreparedModel
from app.agent_runtime.middleware_registry import never_runs
from app.agent_runtime.runtime_config import AgentConfig
from app.llm_gateway.contracts import Route
from app.llm_gateway.credentials import gateway_enabled
from app.llm_gateway.transports import through_agentgateway

UNSUPPORTED = "prepared_run_unsupported"


class PreparedRunUnsupportedError(RuntimeError):
    """The run needs something a prepared lease cannot support; fail pre-marker."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        self.code = f"{UNSUPPORTED}:{reason}"
        super().__init__(self.code)


def unsupported(reason: str) -> PreparedRunUnsupportedError:
    return PreparedRunUnsupportedError(reason)


LEGACY_FALLBACK_REASONS: frozenset[str] = frozenset(
    {
        "execution_receipt",
        "attachment_input",
        "document_input",
        "child_mcp",
        "child_model_missing",
        "child_skills",
        "guardrail_policy",
        "unattended_approval",
        "tool_approval",
        "tool_default",
        "tool_policy",
        "llm_credential_missing",
        "memory_tools",
        "middleware",
        "model_fallback",
        "model_params",
        "provider",
        "provider_middleware",
        "recursion_limit",
        "runtime_profile",
        "skill_execution",
        "workflow_resume_schema",
    }
)


def is_legacy_fallback(reason: str) -> bool:
    """``True`` for root or ``child:<name>:`` reasons in the fallback allowlist."""

    parts = reason.split(":")
    if parts[0] == "child" and len(parts) >= 3:
        parts = parts[2:]
    return parts[0] in LEGACY_FALLBACK_REASONS


def lease_model_spec(
    *,
    provider: str,
    model_name: str,
    api_key: str | None,
    base_url: str | None,
    model_params: Mapping[str, Any] | None,
    context_window: int | None,
    subject: str = "",
    route: Route | None = None,
) -> LeaseModelSpec:
    """Return a fresh lease model spec; never touches the shared model cache."""

    if provider not in SUPPORTED_PROVIDERS:
        raise unsupported(f"{subject}provider:{provider}")
    if api_key is None or (
        not api_key
        and not (route and route.credential_id is not None and through_agentgateway(route))
    ):
        raise unsupported(f"{subject}llm_credential_missing")
    params = dict(model_params or {})
    if "recursion_limit" in params:
        raise unsupported(f"{subject}recursion_limit")
    if not gateway_enabled("chat_lease") and (
        "reasoning_effort" in params
        or (provider == "openai_compatible" and model_name == "claude-opus-5-5")
    ):
        from app.agent_runtime.lease_bound_model import reject_transport_overrides

        reject_transport_overrides(params, where="lease model params")
        raise unsupported(f"{subject}model_params")
    if context_window and "context_window" not in params:
        params["context_window"] = context_window
    return LeaseModelSpec(
        provider=provider,
        model_name=model_name,
        api_key=api_key,
        base_url=base_url,
        params=params,
    )


def lease_model_spec_for(cfg: AgentConfig, *, subject: str = "") -> LeaseModelSpec:
    from app.agent_runtime.runtime.gateway_chat import (
        _candidate_key,
        _model_chain,
        chat_route,
        limits_for,
        purpose_for,
    )

    def make(entry: dict[str, Any], *, primary: bool) -> LeaseModelSpec:
        catalog = cfg.model_catalog if primary else entry.get("catalog") or {}
        key = _candidate_key(cfg, entry)
        route = (
            chat_route(cfg, entry, key or "", primary=primary)
            if gateway_enabled("chat_lease")
            else None
        )
        spec = lease_model_spec(
            provider=entry["provider"],
            model_name=entry["model_name"],
            api_key=key,
            base_url=entry.get("base_url"),
            model_params=cfg.model_params,
            context_window=cfg.context_window if primary else catalog.get("context_window"),
            subject=subject,
            route=route,
        )
        if route is None:
            return spec
        return replace(
            spec,
            gateway=PreparedModel(
                route=route,
                purpose=purpose_for(cfg),
                limits=limits_for(cfg),
                catalog=dict(catalog),
                credential_version=(
                    cfg.resolved_model_credential_version
                    if primary or "api_key" not in entry
                    else entry.get("resolved_credential_version")
                ),
            ),
        )

    primary, *fallbacks = _model_chain(cfg)
    model = make(primary, primary=True)
    if not fallbacks:
        return model
    if model.gateway is None:
        raise unsupported(f"{subject}model_fallback")
    backups = tuple(
        make(entry, primary=False)
        for entry in fallbacks
        if "api_key" not in entry or entry.get("api_key") is not None
    )
    return replace(model, gateway=replace(model.gateway, fallbacks=backups))


def configured_middleware_types(
    middleware_configs: Iterable[Mapping[str, Any]] | None,
    builtin_types: frozenset[str],
) -> list[str]:
    """Configured middleware types the lease would have to install (none allowed).

    A stored type that never runs (unknown or disabled) installs nothing on either path.
    """

    return [
        str(config.get("type"))
        for config in middleware_configs or ()
        if config.get("type") not in builtin_types
        and not never_runs(str(config.get("type")))
        and not (config.get("type") == "model_retry" and gateway_enabled("chat_lease"))
    ]


def require_frozen_connections(
    configs: Iterable[Mapping[str, Any]], *, excluded: bool, subject: str = ""
) -> None:
    """The lease cannot run ConnectionGuard's live per-call checks and interrupts."""
    from app.authz.runtime_access_planner import runtime_access_enforced

    if runtime_access_enforced() and (excluded or any(c.get("credential_id") for c in configs)):
        raise unsupported(f"{subject}middleware:connection_guard")


def require_lease_supported(
    cfg: AgentConfig,
    *,
    builtin_types: frozenset[str],
    provider_middleware: Sequence[Any],
    memory_write_policy: str,
    team_memory: bool = False,
    subject: str = "",
) -> None:
    """Raise ``PreparedRunUnsupportedError`` for any shape the lease cannot carry."""

    if cfg.runtime_profile != "standard":
        raise unsupported(f"{subject}runtime_profile:{cfg.runtime_profile}")
    if cfg.model_fallback_chain and (
        not gateway_enabled("chat_lease")
        or any(not entry.get("model_id") for entry in cfg.model_fallback_chain)
    ):
        raise unsupported(f"{subject}model_fallback")
    configured = configured_middleware_types(cfg.middleware_configs, builtin_types)
    if configured:
        raise unsupported(f"{subject}middleware:{configured[0]}")
    if provider_middleware:
        raise unsupported(f"{subject}provider_middleware:{cfg.provider}")
    require_frozen_connections(
        cfg.tools_config, excluded=bool(cfg.access_plan and cfg.access_plan.excluded)
    )
    stored = cfg.runtime_policy.source == "stored"
    if cfg.agent_skills and not stored:
        raise unsupported(f"{subject}skill_execution")
    if cfg.user_id is not None and memory_write_policy != "off" and not team_memory:
        raise unsupported(f"{subject}memory_tools")
    from app.approvals.tool_modes import has_default, plan_for

    plan = plan_for(cfg)
    if plan is not None and plan.relaxes:
        raise unsupported(f"{subject}tool_approval")
    if has_default(cfg.tools_config):
        raise unsupported(f"{subject}tool_default")
    if cfg.tool_risk is not None and any(
        not policy.preapprove_tier3
        or policy.enabled is not None
        or policy.default_mode is not None
        or policy.allowed is not None
        or key.startswith("skill:")
        for key, policy in cfg.tool_risk.tools.items()
    ):
        raise unsupported(f"{subject}tool_policy")
