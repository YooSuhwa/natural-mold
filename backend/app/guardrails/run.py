"""Which guardrail a run gets.

Runs whose entry resolved the company policy carry the result on ``AgentConfig``
(``guardrail_resolved``; ``policy.resolve``, pinned on the run). Anything else falls back
to the installation default (``GUARDRAIL_DEFAULT_TEMPLATE``) so it is never less guarded.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from app.config import settings
from app.guardrails.events import RunScope
from app.guardrails.middleware import Guard
from app.guardrails.rules import RuleSet, builtin
from app.guardrails.templates import policy_rules_to_json


class UnknownGuardrailTemplateError(ValueError):
    """``GUARDRAIL_DEFAULT_TEMPLATE`` names no built-in template; the run must not go unchecked."""


def rules_for(runtime_profile: str) -> RuleSet | None:
    """The rule set for a run of ``runtime_profile``; ``None`` when guardrails are off.

    Only standard (user-built) agents: builder, assistant and other hidden profiles run
    Moldy's own prompts and are listed in the plan's uncovered-path table (§3.4.1).
    """
    name = settings.guardrail_default_template.strip()
    if not name or runtime_profile != "standard":
        return None
    rules = builtin(name)
    if rules is None:
        raise UnknownGuardrailTemplateError(f"unknown GUARDRAIL_DEFAULT_TEMPLATE {name!r}")
    return rules


def effective_rules(cfg: Any) -> RuleSet | None:
    """The run's rule set: the resolved company policy, else the installation default."""
    if getattr(cfg, "guardrail_resolved", False):
        return cfg.guardrail_rules
    return rules_for(cfg.runtime_profile)


def guard_for(
    rules: RuleSet | None,
    tenant_id: uuid.UUID | None,
    scope: RunScope | None = None,
    *,
    interactive: bool = True,
) -> Guard | None:
    """``interactive=False`` for runs nobody can approve (scheduled runs)."""
    if rules is None:
        return None
    return Guard(rules, tenant_id, scope, interactive=interactive)


def guardrail_versions(rules: RuleSet | None, tool_risk: Any) -> dict[str, str]:
    """What a prepared lease's digest records about the run's guardrails."""
    snapshot = {
        "rules": policy_rules_to_json(rules) if rules is not None else None,
        "tool_risk": dict(tool_risk.actions) if tool_risk is not None else None,
    }
    if tool_risk is not None and tool_risk.tools:  # only when set: earlier digests are kept
        snapshot["tool_policies"] = {
            key: value.to_json() for key, value in sorted(tool_risk.tools.items())
        }
    encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
    return {"guardrails": hashlib.sha256(encoded.encode()).hexdigest()}
