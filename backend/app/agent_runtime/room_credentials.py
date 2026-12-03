"""Non-secret identities of the connections captured by a Rooms agent graph."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.identity import AgentRunIdentity, AgentRunSource
from app.authz.run_decisions import fresh_run_decision_scope
from app.error_codes import agent_not_found

if TYPE_CHECKING:
    from app.agent_runtime.prepared_run_input_builder import PreparedChildSource
    from app.agent_runtime.room_model_connections import RoomModelConnection
    from app.agent_runtime.room_resource_connections import RoomSkillConnection, RoomToolConnection
    from app.agent_runtime.runtime_config import AgentConfig, PreparedRunLease
    from app.authz.room_execution_context import RoomExecutionContext


@dataclass(frozen=True, slots=True)
class RoomActorPolicy:
    identity: AgentRunIdentity
    models: tuple[RoomModelConnection, ...]
    tools: tuple[RoomToolConnection, ...]
    skill_ids: tuple[UUID, ...]
    skill_connections: tuple[RoomSkillConnection, ...]

    @property
    def model_id(self) -> UUID:
        return self.models[0].model_id


def room_actor_policy(cfg: AgentConfig) -> RoomActorPolicy:
    from app.agent_runtime.room_model_connections import room_model_connections
    from app.agent_runtime.room_resource_connections import RoomToolConnection

    ctx = cfg.room_execution
    if ctx is None:
        raise agent_not_found()
    if not (
        cfg.agent_id
        and cfg.agent_owner_user_id
        and cfg.credential_subject_user_id
        and cfg.caller_user_id == str(ctx.user_id)
        and cfg.identity_mode
        and cfg.agent_runtime_name
    ):
        raise agent_not_found()
    agent_id = UUID(cfg.agent_id)
    source = AgentRunSource.CHAT if agent_id == ctx.agent_id else AgentRunSource.SUBAGENT
    identity = AgentRunIdentity(
        agent_id=agent_id,
        agent_owner_user_id=UUID(cfg.agent_owner_user_id),
        caller_user_id=ctx.user_id,
        credential_subject_user_id=UUID(cfg.credential_subject_user_id),
        identity_mode=cfg.identity_mode,
        runtime_name=cfg.agent_runtime_name,
        source=source,
    )
    tools = tuple(
        RoomToolConnection.from_config(config)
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
        plan = await room_actor_access(db, context, policy.identity)
        await recheck_model_connections(
            db, plan.agent, AgentCredentialAccess(context, policy.identity), policy.models
        )
        await recheck_resource_connections(
            db, plan, policy.tools, policy.skill_ids, policy.skill_connections
        )


def prepared_actor_policies(
    cfg: AgentConfig, children: tuple[PreparedChildSource, ...]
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

    # Only the SDK's implicit general-purpose child runs as its parent's identity.
    # The census stores the exact participant path as the descriptor's second field.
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


def room_actor_digests(policies: Mapping[str, RoomActorPolicy]) -> dict[str, str]:
    return {
        f"room_actor:{path}": hashlib.sha256(
            json.dumps(asdict(policy), sort_keys=True, default=str, separators=(",", ":")).encode()
        ).hexdigest()
        for path, policy in policies.items()
    }
