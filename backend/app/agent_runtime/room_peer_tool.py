"""A root Room tool that parks the sender and reads its child's verified reply."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Annotated, Any
from uuid import UUID

from langchain_core.tools import InjectedToolCallId, StructuredTool
from langgraph.types import interrupt
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_config import AgentConfig
from app.approvals.tool_modes import DELEGATION, ToolApprovalPlan, plan_for
from app.authz.conversation_agent_checks import current_authz
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.service import AuthzService
from app.chat_recovery.identity import recovery_digest
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_peer_fields import ROOM_PEER_TOOL, checked_peer_call
from app.conversation_gate.room_question_fields import (
    MAX_QUESTION_CHARS,
    room_question_runtime_enabled,
)
from app.database import tenant_session
from app.guardrails.policy import tool_risk_from_settings
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.models.room import Room
from app.services.room_authors import load_room_authors
from app.services.room_peer_delegations import (
    admit_peer_question,
    allowed_peer_target,
    peer_ancestry,
)
from app.services.room_peer_reply import read_worker_peer_reply, replaying_peer_wait
from app.tools.keys import agent_ref

type PeerTargets = tuple[tuple[str, str], ...]


async def peer_targets(
    db: AsyncSession,
    context: RoomExecutionContext,
    policy: GatePolicy,
    plan: ToolApprovalPlan,
    authz: AuthzService,
) -> PeerTargets:
    from app.services.room_collaboration import planned_step

    if context.automation_event_id is not None or await planned_step(
        db, context.request_id, context.assignment_id
    ):
        return ()
    room = await db.get_one(Room, context.room_id)
    current_policy = await read_room_publication_policy(db, context.tenant_id)
    if room_policy_semantic_digest(policy) != room_policy_semantic_digest(current_policy):
        raise GateRejected(GateReason.STALE_POLICY)
    directory = await load_room_authors(db, context, room, authz, policy=current_policy)
    ancestry = await peer_ancestry(db, context)
    candidates = [
        entry
        for entry in directory.roster
        if entry.kind == "agent" and entry.can_request and allowed_peer_target(ancestry, entry.id)
    ]
    if not candidates:
        return ()
    settings = await db.scalar(select(Tenant.settings).where(Tenant.id == context.tenant_id))
    company = await tool_risk_from_settings(
        db,
        context.tenant_id,
        settings,
        resource_key=(DELEGATION.key, *(agent_ref(e.id, e.display_name).key for e in candidates)),
    )
    from dataclasses import replace

    live = replace(plan, company=company)
    result = []
    for entry in candidates:
        target = agent_ref(entry.id, entry.display_name)
        if any(
            (
                layer.company
                and (layer.company.switched_off(DELEGATION) or layer.company.switched_off(target))
            )
            or layer.decide_child(target).kind == "hidden"
            for layer in (plan, live)
        ):
            continue
        label = entry.display_name[:100]
        if entry.role_label:
            label = f"{label} ({entry.role_label[:64]})"
        result.append((str(entry.id), label))
    return tuple(result)


async def configure_room_peers(db: AsyncSession, cfg: AgentConfig) -> None:
    cfg.room_peer_targets = ()
    if not cfg.room_controls_enabled:
        return
    context, policy, plan = cfg.room_execution, cfg.conversation_gate, plan_for(cfg)
    if (
        context is None
        or policy is None
        or not room_question_runtime_enabled(policy)
        or plan is None
        or plan.path != "chat"
        or context.run_id is None
    ):
        return
    run = await db.get_one(ConversationRun, context.run_id)
    prior = None
    if run.source == "resume" and run.parent_run_id is not None:
        parent = await db.get_one(ConversationRun, run.parent_run_id)
        prior = (parent.metadata_json or {}).get("room_peer_target_digest")
        if prior is None:
            return
    cfg.room_peer_targets = await peer_targets(db, context, policy, plan, current_authz())
    if prior is not None and prior != peer_target_stamp(context.tenant_id, cfg.room_peer_targets):
        raise GateRejected(GateReason.STALE_POLICY)


def peer_target_stamp(tenant_id: UUID, targets: PeerTargets) -> str | None:
    return (
        recovery_digest(tenant_id, "room-peer-targets", [list(p) for p in targets])
        if targets
        else None
    )


def bind_run_peers(run: ConversationRun, digest: str | None, *, recovering: bool = False) -> None:
    key = "room_peer_target_digest"
    metadata = run.metadata_json or {}
    if recovering or key in metadata:
        if metadata.get(key) != digest:
            raise GateRejected(GateReason.STALE_POLICY)
    elif digest is not None:
        run.metadata_json = {**metadata, key: digest}


class _PeerQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_id: str
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    tool_call_id: Annotated[str, InjectedToolCallId]


class RoomPeerTool(StructuredTool):
    _executable: Callable[..., Any] = PrivateAttr()
    _room: RoomExecutionContext = PrivateAttr()
    _policy: GatePolicy = PrivateAttr()
    _targets: PeerTargets = PrivateAttr()
    _plan: ToolApprovalPlan = PrivateAttr()

    @classmethod
    def for_config(cls, cfg: AgentConfig) -> RoomPeerTool | None:
        if not cfg.room_peer_targets:
            return None
        room, policy, plan = cfg.room_execution, cfg.conversation_gate, plan_for(cfg)
        if room is None or policy is None or plan is None or not cfg.room_controls_enabled:
            raise GateRejected(GateReason.INVALID_ADMISSION)

        async def ask(
            target_id: str, question: str, tool_call_id: Annotated[str, InjectedToolCallId]
        ) -> str:
            checked = await checked_peer_call(
                policy,
                {
                    "name": ROOM_PEER_TOOL,
                    "args": {"target_id": target_id, "question": question},
                    "id": tool_call_id,
                },
                direction="egress",
            )
            if target_id not in dict(targets) or checked["id"] != tool_call_id:
                raise GateRejected(GateReason.INVALID_ADMISSION)
            authz = current_authz()
            async with tenant_session(room) as db:
                receipt = await replaying_peer_wait(
                    db, room, UUID(target_id), question, tool_call_id
                )
                if receipt is None:
                    current = await read_room_publication_policy(db, room.tenant_id)
                    if room_policy_semantic_digest(current) != room_policy_semantic_digest(policy):
                        raise GateRejected(GateReason.STALE_POLICY)
                    row = await admit_peer_question(
                        db,
                        room,
                        current,
                        plan,
                        target_id=UUID(target_id),
                        call_id=tool_call_id,
                        question=question,
                        authz=authz,
                    )
                    receipt = row.id
                await db.commit()
            pointer = interrupt({"type": "room_peer_wait", "receipt_id": str(receipt)})
            async with tenant_session(room) as db:
                return await read_worker_peer_reply(db, room, receipt, pointer, authz)

        targets = cfg.room_peer_targets
        tool = cls(
            coroutine=ask,
            name=ROOM_PEER_TOOL,
            args_schema=_PeerQuestion,
            description=(
                "Ask a single colleague when the requester asks for a consultation or "
                "when a specific fact only that colleague can provide is essential. "
                "Handle your own writing, calculations and reviews directly. "
                "Send a self-contained question with just the facts they need. "
                "Call only one tool per turn and wait for its reply. When a colleague "
                "asks you, answer them directly. Available colleagues: "
            )
            + json.dumps(targets, ensure_ascii=False),
        )
        tool._executable = ask
        tool._room, tool._policy, tool._targets, tool._plan = room, policy, targets, plan
        return tool

    @property
    def room(self) -> RoomExecutionContext:
        return self._room

    async def check_offered_targets(self) -> None:
        async with tenant_session(self._room) as db:
            current = await peer_targets(db, self._room, self._policy, self._plan, current_authz())
            if current != self._targets:
                raise GateRejected(GateReason.STALE_POLICY)

    def matches(self, room: RoomExecutionContext | None, policy: GatePolicy | None) -> bool:
        return (
            self.coroutine is self._executable
            and (room is None or self._room == room)
            and (
                policy is None
                or room_policy_semantic_digest(self._policy) == room_policy_semantic_digest(policy)
            )
        )


def graph_peer_tool(
    graph: Any, policy: GatePolicy, thread_id: str | None = None, run_id: str | None = None
) -> RoomPeerTool | None:
    nodes = getattr(graph, "nodes", None)
    tools = (
        getattr(getattr(nodes.get("tools"), "bound", None), "tools_by_name", None)
        if isinstance(nodes, Mapping)
        else None
    )
    peer = tools.get(ROOM_PEER_TOOL) if isinstance(tools, Mapping) else None
    if (
        type(peer) is RoomPeerTool
        and peer.matches(None, policy)
        and (
            thread_id is None
            or (thread_id, run_id) == (str(peer.room.conversation_id), str(peer.room.run_id))
        )
    ):
        return peer
    return None
