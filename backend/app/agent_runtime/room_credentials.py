"""Non-secret identities of the connections captured by a Rooms agent graph."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.identity import AgentRunIdentity, AgentRunSource
from app.agent_runtime.room_actor_policy import RoomActorPolicy
from app.authz.run_decisions import fresh_run_decision_scope
from app.error_codes import agent_not_found

if TYPE_CHECKING:
    from app.agent_runtime.runtime_config import AgentConfig, PreparedRunLease
    from app.authz.room_execution_context import RoomExecutionContext


class _PreparedChild(Protocol):
    @property
    def agent_id(self) -> UUID | None: ...

    @property
    def runtime_name(self) -> str: ...

    @property
    def room_actor_policy(self) -> RoomActorPolicy | None: ...


def room_actor_policy(cfg: AgentConfig) -> RoomActorPolicy:
    from app.agent_runtime.room_model_connections import room_model_connections
    from app.agent_runtime.room_resource_connections import (
        capture_room_tool_connection,
    )

    ctx = cfg.room_execution
    if ctx is None:
        raise agent_not_found()
    if not (
        cfg.agent_id
        and cfg.agent_owner_user_id
        and cfg.credential_subject_user_id
        and cfg.caller_user_id == (str(ctx.human_caller) if ctx.human_caller else None)
        and cfg.identity_mode
        and cfg.agent_runtime_name
    ):
        raise agent_not_found()
    agent_id = UUID(cfg.agent_id)
    source = ctx.root_source if agent_id == ctx.agent_id else AgentRunSource.SUBAGENT
    identity = AgentRunIdentity(
        agent_id=agent_id,
        agent_owner_user_id=UUID(cfg.agent_owner_user_id),
        caller_user_id=ctx.human_caller,
        credential_subject_user_id=UUID(cfg.credential_subject_user_id),
        identity_mode=cfg.identity_mode,
        runtime_name=cfg.agent_runtime_name,
        source=source,
    )
    tools = tuple(
        capture_room_tool_connection(config)
        for config in cfg.tools_config
        if config.get("tool_id") and not config.get("is_skill_dependency")
    )
    return RoomActorPolicy(
        identity,
        room_model_connections(cfg),
        tools,
        tuple(UUID(skill["id"]) for skill in cfg.agent_skills or ()),
        cfg.room_skill_connections,
    )


async def recheck_room_actor(
    db: AsyncSession, context: RoomExecutionContext, policy: RoomActorPolicy
) -> None:
    """Reauthorize the original requester's graph, including each captured connection."""
    from app.agent_runtime.credential_access import AgentCredentialAccess
    from app.agent_runtime.room_actor_access import room_actor_access
    from app.agent_runtime.room_model_connections import recheck_model_connections
    from app.agent_runtime.room_resource_connections import recheck_resource_connections

    with fresh_run_decision_scope(consistency="HIGHER_CONSISTENCY"):
        plan = await room_actor_access(
            db,
            context,
            policy.identity,
            clock_approval=any(
                entry.clock_policy_digest is not None or entry.news_policy_digest is not None
                for entry in policy.tools
            ),
        )
        await recheck_model_connections(
            db, plan.agent, AgentCredentialAccess(context, policy.identity), policy.models
        )
        await recheck_resource_connections(
            db, plan, policy.tools, policy.skill_ids, policy.skill_connections
        )


def prepared_actor_policies(
    cfg: AgentConfig, children: tuple[_PreparedChild, ...]
) -> Mapping[str, RoomActorPolicy]:
    if cfg.room_execution is None:
        return {}
    policies = {"root": room_actor_policy(cfg)}
    for child in children:
        policy = child.room_actor_policy
        if (
            policy is None
            or policy.identity.agent_id != child.agent_id
            or policy.identity.runtime_name != child.runtime_name
            or policy.identity.source != AgentRunSource.SUBAGENT
        ):
            raise agent_not_found()
        policies[f"root/{child.runtime_name}"] = policy
    return MappingProxyType(policies)


def prepared_room_actor_policy(
    lease: PreparedRunLease, *, kind: str, descriptor_id: str
) -> RoomActorPolicy:
    from app.agent_runtime.prepared_subagent_catalog import GENERAL_PURPOSE_NAME

    fields = descriptor_id.split(":", 2)
    if (
        len(fields) < 2
        or fields[0] != ("provider" if kind == "summary" else kind)
        or fields[1] not in lease.binding.participant_paths
        or descriptor_id not in lease.descriptor_ids
    ):
        raise agent_not_found()
    path = fields[1]
    if path == f"root/{GENERAL_PURPOSE_NAME}" and path not in lease.room_actor_policies:
        path = "root"
    policy = lease.room_actor_policies.get(path)
    if policy is None:
        raise agent_not_found()
    return policy


def prepared_room_model_id(policy: RoomActorPolicy, descriptor_id: str) -> UUID:
    fields = descriptor_id.split(":", 5)
    if len(fields) < 3 or fields[0] != "provider" or fields[2] != "fallback":
        return policy.model_id
    if len(fields) != 6 or not fields[3].isdecimal():
        raise agent_not_found()
    index = int(fields[3]) + 1
    if index >= len(policy.models):
        raise agent_not_found()
    selected = policy.models[index]
    if (selected.provider, selected.model_name) != (fields[4], fields[5]):
        raise agent_not_found()
    return selected.model_id


def room_actor_digests(policies: Mapping[str, RoomActorPolicy]) -> dict[str, str]:
    digests = {}
    for path, policy in policies.items():
        payload = asdict(policy)
        for tool in payload["tools"]:
            for field in ("clock_policy_digest", "news_policy_digest"):
                if tool[field] is None:
                    del tool[field]
        encoded = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")).encode()
        digests[f"room_actor:{path}"] = hashlib.sha256(encoded).hexdigest()
    return digests
