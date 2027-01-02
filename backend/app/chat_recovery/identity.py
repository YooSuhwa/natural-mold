"""Content pins for replaying an ordinary chat run on a different worker.

The configured pin covers the permission-checked AgentConfig. The prepared pin
covers what the ordinary graph actually received after resolving memory and
runtime tools. Only per-tenant keyed digests leave this module; rotating the
installation key invalidates a suspended run's pin.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import stat
import uuid
from dataclasses import asdict, fields
from functools import lru_cache
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING, Any

from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool

from app.agent_runtime.middleware_registry import never_runs
from app.agent_runtime.run_secrets import collect_secret_values
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.runtime_snapshot_catalog import (
    SnapshotCatalogBuilder,
    normalize_virtual_path,
)
from app.agent_runtime.stream_retry_policy import stream_retry_enabled
from app.authz.tool_definitions import EXECUTION_KEYS
from app.chat_recovery.fence import current_run_fence, lock_run_fence, open_run_session
from app.config import settings
from app.guardrails.events import parse_uuid
from app.guardrails.pinning import _snapshot
from app.llm_gateway.key_reference import gateway_address
from app.security import key_provider
from app.tool_gateway.borrowed_keys import BORROWED_KEY

if TYPE_CHECKING:
    from app.models.conversation_run import ConversationRun

PREPARATION_DIGEST = "recovery_preparation_digest"
ATTACHMENT_LOADER = "recovery_steer_attachment_loader"
RUNTIME_DIGEST_VERSION = "recovery_runtime_digest_version"
CONNECTION_REVISION = "credential_connection_revision"


class RecoveryPolicyChanged(RuntimeError):
    code = "recovery_policy_changed"

    def __init__(self) -> None:
        super().__init__(self.code)


@lru_cache(maxsize=1)
def _runtime_versions() -> dict[str, str]:
    return {
        package: version(package)
        for package in ("deepagents", "langgraph", "langchain", "langchain-core")
    }


def recovery_digest(tenant_id: uuid.UUID, purpose: str, material: Any) -> str:
    """Canonical JSON HMAC using a purpose- and tenant-specific key for recovery records."""
    message = json.dumps(
        material, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()
    domain = f"moldy-chat-recovery-v1|{tenant_id}|{purpose}".encode()
    key = hmac.digest(key_provider.get_active_key().raw, domain, "sha256")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def _scope(cfg: AgentConfig) -> dict[str, Any] | None:
    plan = cfg.access_plan
    if plan is None:
        return None
    return {
        "account": str(plan.subject.account_user_id),
        "principal": plan.subject.principal.fga(),
        "acting_user": str(plan.subject.principal.acting_user_id),
        "decided": sorted(plan.decided),
        "excluded": sorted(
            (
                item.kind,
                str(item.resource_id),
                item.reason,
                item.name or "",
                item.definition_key or "",
            )
            for item in plan.excluded
        ),
        "tools": sorted(str(link.tool_id) for link in plan.tool_links),
        **(
            {"mcp_tools": sorted(str(link.mcp_tool_id) for link in plan.mcp_tool_links)}
            if plan.mcp_tool_links
            else {}
        ),
    }


_SEPARATE_FIELDS = frozenset(
    {
        "org_context",
        "runtime_policy",
        "resolved_model_credential_version",
        "model_default_credential_id",
        "child_spend_models",
        "execution_credentials",
        "room_skill_connections",
        "room_dates",
        "room_instructions",
        "room_instructions_placed",
        "room_resume_signature",
        "access_plan",
        "tool_grants",
        "secret_values",
        "guardrail_rules",
        "conversation_gate",
        "user_profile_context",
        "tool_risk",
        "checkpoint_id",
        "memory_run_id",
        "memory_search_scopes",
        "memory_recall_block",
        "shared_memo",
        "memory_recalls_placed",
        "regeneration_note",
        "regenerated_question",
        "goal_placed",
        "goal_keep_question",
        "recalled_memories",
        "steer_store",
        "connection_requirements",
        "conversation_run_id",
        "staged_models",
        "model_catalog",
        "unplanned_skills",
    }
)


def _pinned_tool(entry: dict[str, Any], version: int) -> dict[str, Any]:
    pinned = {
        key: value
        for key, value in entry.items()
        if key
        not in (
            CONNECTION_REVISION,
            "execution_credential_revision",
            "execution_definition",
            "execution_credential_mode",
            "profile_id",
            BORROWED_KEY,
        )
    }
    revision = entry.get(CONNECTION_REVISION)
    if version == 2 and revision is not None:
        pinned["credentials"] = {CONNECTION_REVISION: revision}
        if entry.get("definition_key") == "mcp":
            pinned.pop("mcp_transport_headers", None)
    return pinned


def _pinned_value(cfg: AgentConfig, name: str) -> Any:
    if name == "agent_skills" and cfg.agent_skills:
        return [{k: v for k, v in s.items() if k != EXECUTION_KEYS} for s in cfg.agent_skills]
    return cfg.model_system_prompt if name == "system_prompt" else getattr(cfg, name)


def _skills_bound(cfg: AgentConfig) -> bool:
    skills = cfg.agent_skills or []
    links = cfg.access_plan.skill_links if cfg.access_plan else ()
    if not skills:
        return not links
    if cfg.room_execution or not links or len(links) != len(skills):
        return False
    expected = {str(link.skill_id) for link in links}
    for raw in skills:
        match raw.get("execution_definition"):
            case ["skill", str(key), str(version), bool()] if (
                raw.get("inspection")
                and key == raw.get("id")
                and len(version) == 64
                and key in expected
            ):
                expected.remove(key)
            case _:
                return False
    return not expected


def _mcp_bound(cfg: AgentConfig) -> bool:
    links = cfg.access_plan.mcp_tool_links if cfg.access_plan else ()
    entries = [
        t for t in cfg.tools_config if t.get("definition_key") == "mcp" or t.get("mcp_server_url")
    ]
    if not entries:
        return not links
    required = {str(link.mcp_tool_id) for link in links}
    bound: set[str] = set()
    for entry in entries:
        key = entry.get("mcp_tool_id")
        if (
            not key
            or not entry.get("mcp_server_id")
            or not entry.get("mcp_server_url")
            or entry.get("mcp_server_transport") not in {"sse", "streamable_http"}
            or not isinstance(entry.get("mcp_approved_definition"), dict)
            or not entry.get("mcp_reviewed_fingerprint")
        ):
            return False
        bound.add(str(key))
    return len(bound) == len(entries) and (cfg.access_plan is None or required == bound)


def _pinnable_model_key(cfg: AgentConfig) -> bool:
    """An ID-only model needs a revision to detect a replacement during suspension."""
    if cfg.api_key:
        return True
    return (
        cfg.api_key == ""
        and parse_uuid(cfg.resolved_model_credential_id) is not None
        and bool(cfg.resolved_model_credential_version)
        and gateway_address(cfg.provider, cfg.base_url)
    )


def child_runtime_pin(cfg: AgentConfig, spec: dict[str, Any]) -> str | None:
    """Pin the trusted one-hop child at assembly, before discarding its authorized config."""
    plan = cfg.access_plan
    if (
        not _pinnable_model_key(cfg)
        or not cfg.resolved_model_credential_id
        or not cfg.model_id
        or not _skills_bound(cfg)
        or cfg.model_fallback_chain
        or cfg.workflow_tools
        or (plan and plan.sub_agent_links)
        or not _mcp_bound(cfg)
    ):
        return None
    try:
        return recovery_digest(
            cfg.org_context.tenant_id,
            "managed-child",
            {
                "config": {
                    f.name: (
                        [
                            {
                                k: v
                                for k, v in t.items()
                                if k
                                not in (
                                    "execution_credential_revision",
                                    "execution_definition",
                                    "execution_credential_mode",
                                    "profile_id",
                                    BORROWED_KEY,
                                )
                            }
                            for t in cfg.tools_config
                        ]
                        if f.name == "tools_config"
                        else _pinned_value(cfg, f.name)
                    )
                    for f in fields(cfg)
                    if f.name not in _SEPARATE_FIELDS
                },
                "scope": _scope(cfg),
                "version": cfg.resolved_model_credential_version,
                "default": cfg.model_default_credential_id,
                "retry": stream_retry_enabled(cfg.provider),
                "tools": [convert_to_openai_tool(t) for t in spec["tools"]],
                "middleware": [
                    f"{type(m).__module__}.{type(m).__qualname__}"
                    for m in spec.get("middleware", ())
                ],
            },
        )
    except (TypeError, ValueError):
        return None


def _managed_children(cfg: AgentConfig) -> list[dict[str, Any]] | None:
    from app.agent_runtime.delegated_child_control import task_lifecycles

    targets = task_lifecycles(cfg.subagents_config)
    children = []
    if not targets or len(targets) != len(cfg.subagents_config or ()):
        return None
    if cfg.access_plan and {link.sub_agent_id for link in cfg.access_plan.sub_agent_links} != {
        t.child_agent_id for t in targets.values()
    }:
        return None
    for spec in cfg.subagents_config or ():
        target = targets.get(spec.get("name", ""))
        if (
            not target
            or not target.recovery_pin
            or str(target.conversation_id) != cfg.thread_id
            or target.context != cfg.org_context
            or "runnable" in spec
            or "graph_id" in spec
        ):
            return None
        children.append(
            {
                "id": str(target.child_agent_id),
                "role": target.role,
                "pin": target.recovery_pin,
                "description": spec.get("description"),
                "prompt": spec.get("system_prompt"),
                "permissions": [
                    (p.operations, p.paths, p.mode) for p in spec.get("permissions", ())
                ],
                "interrupts": spec.get("interrupt_on"),
            }
        )
    return children


def recovery_runtime_digest(cfg: AgentConfig, *, version: int = 1) -> str | None:
    """The authorized configuration before graph preparation, or None for an unpinnable run.

    Version 2 (``pin_recovery_digest``) pins a tool's OAuth credential by its connection
    revision instead of its token values: another run's token refresh of the same
    connection does not stop a takeover, a reconnect or key change does. Version 1 hashes
    the values, as runs pinned before version 2 were.
    """
    attachments = cfg.attachment_inputs
    if (
        cfg.runtime_profile != "standard"
        or cfg.run_path != "chat"
        or cfg.room_resume_signature is not None
        or not cfg.guardrail_resolved
        or not cfg.agent_id
        or cfg.user_id != str(cfg.org_context.user_id)
        or not cfg.model_id
        or not cfg.resolved_model_credential_id
        or not _pinnable_model_key(cfg)
        or (attachments is not None and (attachments.files or attachments.load is None))
        or not _skills_bound(cfg)
        or (version != 2 and cfg.agent_skills)
        or cfg.workflow_tools
        or cfg.past_conversations
        or cfg.conversation_messages
        or any(not never_runs(str(config.get("type"))) for config in cfg.middleware_configs or ())
        or cfg.model_fallback_chain
        or not _mcp_bound(cfg)
    ):
        return None
    if cfg.access_plan and cfg.access_plan.sub_agent_links and not cfg.subagents_config:
        return None
    values = {
        field.name: _pinned_value(cfg, field.name)
        for field in fields(cfg)
        if field.name not in _SEPARATE_FIELDS
    }
    values["tools_config"] = [_pinned_tool(entry, version) for entry in cfg.tools_config]
    redaction = set(cfg.secret_values)
    if version == 2:
        for entry in cfg.tools_config:
            if entry.get(CONNECTION_REVISION) is not None:
                redaction -= collect_secret_values(entry.get("credentials"))
                if entry.get("definition_key") == "mcp":
                    redaction -= collect_secret_values(entry.get("mcp_transport_headers"))
    if cfg.async_subagents and not cfg.subagents_config:
        return None
    if cfg.subagents_config:
        children = _managed_children(cfg)
        if not children or cfg.room_execution:
            return None
        if cfg.async_subagents:
            if (
                version != 2
                or not settings.team_messaging_enabled
                or not settings.inbox_agent_sources_enabled
                or cfg.run_path != "chat"
                or cfg.independent_job
                or cfg.goal_context
                or cfg.goal_followup
            ):
                return None
            roles = {(c["id"], c["role"]) for c in children}
            seen: set[str] = set()
            for target in cfg.async_subagents:
                if (
                    (target.agent_id, target.name) not in roles
                    or target.agent_id in seen
                    or target.update_strategy not in ("enqueue", "interrupt")
                ):
                    return None
                seen.add(target.agent_id)
            values["async_subagents"] = [asdict(t) for t in cfg.async_subagents]
        values["subagents_config"] = children
    if cfg.subagents_config or cfg.api_key == "":
        values["resolved_model_credential_version"] = cfg.resolved_model_credential_version
    if cfg.room_instructions is not None:
        values["room_instructions"] = cfg.room_instructions
    if cfg.child_spend_models:
        values["child_spend_models"] = {
            name: {
                "model_id": str(model.model_id),
                "input_rate": model.input_rate,
                "output_rate": model.output_rate,
            }
            for name, model in cfg.child_spend_models.items()
        }
    if attachments is not None:
        values["attachment_inputs"] = {"steer_loader": 1, "vision": attachments.supports_vision}
    if settings.chat_steer_enabled and cfg.steer_store is None:
        values["steer_delivery_unavailable"] = True
    context = cfg.org_context
    material = {
        "versions": _runtime_versions(),
        "config": values,
        "tenant": str(context.tenant_id),
        "org": str(context.org_id),
        "user": str(context.user_id),
        "is_super_user": context.is_super_user,
        "scope": _scope(cfg),
        "runtime_policy": [cfg.runtime_policy.source, cfg.runtime_policy.canonical_json],
        "tool_grants": sorted(cfg.tool_grants),
        "redaction_values": sorted(redaction),
        "guardrails": _snapshot(cfg.guardrail_rules, cfg.tool_risk, cfg.conversation_gate),
    }
    if room := cfg.room_execution:
        from app.agent_runtime.room_runtime_identity import room_execution_identity

        material["room_execution"] = room_execution_identity(room)
        material["room_model_connection"] = {
            "model_default_credential_id": cfg.model_default_credential_id,
            "credential_version": cfg.resolved_model_credential_version,
        }
    if stream_retry_enabled(cfg.provider):
        material["model_attempt_budget_version"] = 1
    try:
        return recovery_digest(context.tenant_id, "config", material)
    except (TypeError, ValueError):
        return None


def pin_recovery_digest(run: ConversationRun, cfg: AgentConfig) -> bool:
    """Pin ``cfg`` on ``run`` for a later takeover (version 2); ``False`` for an
    unpinnable run."""
    digest = recovery_runtime_digest(cfg, version=2)
    if digest is None:
        return False
    run.recovery_runtime_digest = digest
    run.metadata_json = {**(run.metadata_json or {}), RUNTIME_DIGEST_VERSION: 2}
    return True


def recovery_digest_version(run: ConversationRun) -> int:
    """The digest version ``run`` was pinned with (1 for runs pinned before version 2)."""
    return 2 if (run.metadata_json or {}).get(RUNTIME_DIGEST_VERSION) == 2 else 1


def recovery_pin_matches(run: ConversationRun, cfg: AgentConfig) -> bool:
    """``cfg`` is what ``run`` pinned, in the digest version it was pinned with."""
    version = recovery_digest_version(run)
    pinned = run.recovery_runtime_digest
    return bool(pinned) and recovery_runtime_digest(cfg, version=version) == pinned


def _memo_hash(root: Path, virtual_path: str) -> str | None:
    """Use the same bounded regular-file snapshot as prepared Deep Agents runs."""
    path = root / normalize_virtual_path(virtual_path).lstrip("/")
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("unversioned memo source")
    except FileNotFoundError:
        return None
    return SnapshotCatalogBuilder().add_file(virtual_path, root=root, source=path, kind="memory")


async def verify_prepared_recovery_inputs(
    cfg: AgentConfig,
    *,
    system_prompt: str,
    tools: list[BaseTool],
    middleware: list[Any],
    interrupts: dict[str, Any] | None,
    permissions: list[Any],
    write_policy: str,
    memory_sources: list[str] | None,
    data_dir: Path,
) -> None:
    """Bind the inputs the root graph will consume, before invoking any model/tool."""
    fence = current_run_fence()
    if fence is None:
        return
    if (
        cfg.thread_id != str(fence.conversation_id)
        or cfg.org_context.tenant_id != fence.tenant.tenant_id
        or cfg.org_context.org_id != fence.tenant.org_id
        or cfg.org_context.user_id != fence.tenant.user_id
        or (cfg.room_execution is not None and cfg.room_execution.run_id != fence.run_id)
    ):
        raise RecoveryPolicyChanged
    try:
        material = {
            "prompt": system_prompt,
            "tools": [convert_to_openai_tool(tool) for tool in tools],
            "middleware": [f"{type(m).__module__}.{type(m).__qualname__}" for m in middleware],
            "interrupts": interrupts,
            "permissions": [(item.operations, item.paths, item.mode) for item in permissions],
            "memory_write": write_policy,
            "memory_read": cfg.memory_search_scopes,
            "recall": cfg.memory_recall_block,
            "recall_refs": cfg.recalled_memories,
            **({"shared_memo": cfg.shared_memo} if cfg.shared_memo else {}),
            "memos": {
                path: await asyncio.to_thread(_memo_hash, data_dir, path)
                for path in memory_sources or ()
            },
        }
        digest = recovery_digest(cfg.org_context.tenant_id, "preparation", material)
    except (TypeError, ValueError, OSError):
        if fence.generation == 1:
            return
        raise RecoveryPolicyChanged from None
    async with open_run_session(fence) as db:
        run = await lock_run_fence(db, fence)
        metadata = run.metadata_json or {}
        stored = metadata.get(PREPARATION_DIGEST)
        if stored is None and fence.generation == 1:
            run.metadata_json = {**metadata, PREPARATION_DIGEST: digest}
            await db.commit()
        elif not isinstance(stored, str) or not hmac.compare_digest(
            stored.encode(), digest.encode()
        ):
            raise RecoveryPolicyChanged
