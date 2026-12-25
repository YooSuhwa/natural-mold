"""Agent settings only the owner may change (ADR-023, shared agent editing).

An editor saves the rest of a shared agent. What protects the owner when the agent runs
as them — the model connection, how accounts are used, what asks a person first, the
input/output guards, the call limits and what a run may look up — stays the owner's.

Every writer asks ``require_owner_settings`` (or ``changed_owner_settings``) with the values
it is about to store. They are compared with the stored ones, so sending a setting back
unchanged is always accepted, and a request that changes one is refused as a whole.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any, Final
from uuid import UUID

from sqlalchemy import Select, select

from app.agent_runtime.runtime_policy import RuntimePolicyV1
from app.authz.agent_access import is_owner
from app.authz.error_codes import authorization_error
from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.credential import Credential

OWNER_MIDDLEWARES: Final = (
    "human_in_the_loop",
    "pii",
    "model_call_limit",
    "tool_call_limit",
)
OWNER_SETTINGS: Final = (
    "model_connection",
    "identity_mode",
    "tool_approval",
    "reference",
    "recursion_limit",
    *OWNER_MIDDLEWARES,
    "guardrails",
)
_STORED: Final = (
    "llm_credential_id",
    "identity_mode",
    "runtime_policy",
    "model_params",
    "middleware_configs",
)


def owner_only(settings: list[str]) -> AppError:
    """``403 owner_only_settings``; ``details.settings`` names what to ask the owner for."""
    return authorization_error("owner_only_settings", {"settings": settings})


def _policy(raw: Any) -> RuntimePolicyV1:
    if raw is None:
        return RuntimePolicyV1(version=1)
    return raw if isinstance(raw, RuntimePolicyV1) else RuntimePolicyV1.model_validate(raw)


def _protected(values: dict[str, Any]) -> dict[str, str]:
    policy = _policy(values["runtime_policy"])
    approval = policy.tool_approval
    found: dict[str, Any] = {
        "model_connection": str(values["llm_credential_id"] or ""),
        "identity_mode": values["identity_mode"],
        "tool_approval": None
        if approval is None or approval.is_default
        else approval.model_dump(mode="json", exclude_none=True),
        "reference": [policy.past_conversations, policy.conversation_messages],
        "recursion_limit": (values["model_params"] or {}).get("recursion_limit"),
    }
    for kind in OWNER_MIDDLEWARES:
        found[kind] = [
            entry.get("params") or {}
            for entry in values["middleware_configs"] or []
            if str(entry.get("type", "")).lower() == kind
        ]
    return {name: json.dumps(value, sort_keys=True) for name, value in found.items()}


def owner_keys(agent: Agent, key_ids: Iterable[UUID | None]) -> Select[tuple[UUID]]:
    """Which of ``key_ids`` belong to the agent's owner."""
    asked = {key_id for key_id in key_ids if key_id}
    return select(Credential.id).where(
        Credential.id.in_(asked), Credential.user_id == agent.user_id
    )


def changed_owner_settings(agent: Agent, ctx: OrgContext, **changes: Any) -> list[str]:
    """The owner's settings ``changes`` (Agent column names) would alter; none for the owner."""
    if is_owner(agent, ctx):
        return []
    stored = {name: getattr(agent, name) for name in _STORED}
    before, after = _protected(stored), _protected({**stored, **changes})
    return [name for name in before if before[name] != after[name]]


def require_owner_settings(agent: Agent, ctx: OrgContext, **changes: Any) -> None:
    if changed := changed_owner_settings(agent, ctx, **changes):
        raise owner_only(changed)
