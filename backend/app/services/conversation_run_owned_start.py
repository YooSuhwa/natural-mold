"""Prepare an ordinary conversation worker or adopt an already claimed continuation."""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Callable
from functools import partial
from typing import Any

from app.agent_runtime.langgraph_agent_stream_runner import execute_agent_stream_langgraph
from app.agent_runtime.room_clock_approval import bind_run_clock, selected_clock_id
from app.agent_runtime.room_text_surface import configure_room_text
from app.agent_runtime.runtime.stream_guard import (
    configured_attempts,
    tracks_recovery_budget,
)
from app.agent_runtime.runtime_config import (
    AgentConfig,
    AssistantGraphConfig,
    BuilderGraphConfig,
    WorkflowEditGraphConfig,
)
from app.authz.worker_conversation_scope import WorkerConversationTarget
from app.chat_recovery.fence import ExecutionPermissionChanged
from app.chat_recovery.identity import (
    RecoveryPolicyChanged,
    recovery_pin_matches,
)
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_resume import require_room_resume
from app.dependencies import CurrentUser
from app.observability.conversation_privacy import conversation_trace_scope
from app.schemas.conversation_graph_input import INBOX_INPUT_MARKER
from app.services import prepared_conversation_start as prepared_start
from app.services.conversation_run_fence import RunFence, RunOwnershipLost, lock_run_fence
from app.services.conversation_run_task_registry import _tenant_session, worker_attr
from app.services.conversation_run_transitions import _execution_target, _transition_to_running
from app.services.run_feature_settings import configure_run_steering


def _ordinary_user_input(payload: Any) -> bool:
    """Only a new single text message. Compound resources and branch edits need new proofs."""
    if not isinstance(payload, dict) or set(payload) != {"messages"}:
        return False
    messages = payload["messages"]
    if not isinstance(messages, list) or len(messages) != 1:
        return False
    message = messages[0]
    if not isinstance(message, dict) or (message.get("role") or message.get("type")) not in {
        "user",
        "human",
    }:
        return False
    if message.keys() - {"role", "type", "id", "content", "additional_kwargs", "response_metadata"}:
        return False
    if message.get("additional_kwargs") or message.get("response_metadata") not in (
        None,
        {},
        {INBOX_INPUT_MARKER: True},
    ):
        return False
    content = message.get("content")
    if isinstance(content, str):
        return "<resource-context-json>" not in content
    return (
        bool(content)
        and isinstance(content, list)
        and all(
            isinstance(part, dict)
            and set(part) == {"type", "text"}
            and part["type"] == "text"
            and isinstance(part["text"], str)
            and "<resource-context-json>" not in part["text"]
            for part in content
        )
    )


async def prepare_owned_start(
    *,
    run_id: uuid.UUID,
    conversation_id: uuid.UUID,
    cfg: AgentConfig,
    user: CurrentUser,
    input_payload: Any,
    moldy_source: str,
    executor_fn: Any,
    attachment_ids: list[uuid.UUID] | None,
    config_transform: Callable[[AgentConfig], AgentConfig] | None,
    worker_instance_id: str,
    started_at: float,
    recovery_fence: RunFence | None,
) -> tuple[prepared_start.PreparedRunStart, AgentConfig, Any]:
    target = _execution_target(run_id, conversation_id, cfg)
    if recovery_fence is not None:
        if (
            recovery_fence.run_id != run_id
            or recovery_fence.conversation_id != conversation_id
            or recovery_fence.worker_instance_id != worker_instance_id
        ):
            raise RunOwnershipLost("Mismatched continuation")
        async with _tenant_session(cfg.org_context) as session:
            run = await lock_run_fence(session, recovery_fence)
            if cfg.room_controls_enabled and (room := cfg.room_execution) is not None:
                from app.agent_runtime.room_news_connection import selected_room_news
                from app.services.room_run_news_selection import bind_configured_room_news

                bind_run_clock(run, selected_clock_id(cfg.tools_config), recovering=True)
                await bind_configured_room_news(
                    session, run, room, selected_room_news(cfg.tools_config), recovering=True
                )
            configure_run_steering(run, cfg)
            if run.runtime_materialized_at:
                from app.agent_runtime.prepared_run_registry import get_prepared_run_registry
                from app.services.team_takeover import transfer

                grant = transfer.get()
                if (
                    not grant
                    or grant.fence != recovery_fence
                    or grant.executor is not executor_fn
                    or grant.lease.digest != run.runtime_materialization_sha256
                ):
                    raise RecoveryPolicyChanged
                lease = grant.lease
                get_prepared_run_registry().acquire(
                    lease.binding, token=lease.token, digest=lease.digest
                )
                session.expunge(run)
                return (
                    prepared_start.PreparedRunStart(
                        run, True, executor=executor_fn, binding=lease.binding
                    ),
                    dataclasses.replace(cfg, secret_values=set(lease.secret_values)),
                    None,
                )
            if not recovery_pin_matches(run, cfg):
                raise RecoveryPolicyChanged
            session.expunge(run)
        return prepared_start.PreparedRunStart(run, True), cfg, input_payload

    if not cfg.room_execution and not cfg.independent_job:
        from sqlalchemy import select

        from app.authz.execution_access import Pins, check_access
        from app.authz.execution_mode import available
        from app.models.conversation_run import ConversationRun
        from app.models.execution_contract import Participant
        from app.services.moldy_context import pin_unasked_run

        async with _tenant_session(cfg.org_context) as session:
            version = await session.scalar(
                select(ConversationRun.execution_contract_version).where(
                    ConversationRun.id == run_id
                )
            )
            if version is not None:
                actor = await session.scalar(
                    select(Participant.participant_id).where(
                        Participant.run_id == run_id, Participant.parent_path_id.is_(None)
                    )
                )
                ctx = cfg.org_context
                if version != 1 or not actor or not available(ctx.tenant_id, ctx.org_id):
                    raise ExecutionPermissionChanged("Execution permission changed")
                decision = await check_access(session, actor, "prepare", Pins(ctx))
                if decision.code == "held":
                    from app.chat_recovery.fence import ExecutionAuthorityUnavailable

                    raise ExecutionAuthorityUnavailable(
                        "Execution authority temporarily unavailable"
                    )
                if not decision.allowed:
                    raise ExecutionPermissionChanged("Execution permission changed")
            elif cfg.run_path == "chat" and cfg.org_context:
                await pin_unasked_run(session, cfg.org_context, run_id)
                await session.commit()
    conversation = WorkerConversationTarget(conversation_id, cfg.org_context)
    if cfg.room_text_only:
        if attachment_ids or moldy_source not in {"chat", "start", "resume"}:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if moldy_source == "resume":
            require_room_resume(cfg, run_id, input_payload)
    else:
        input_payload, attachment_inputs = await worker_attr("_prepare_turn_attachment_inputs")(
            run_id,
            conversation,
            cfg.model_id,
            attachment_ids,
            input_payload,
            tag_input=moldy_source != "resume",
        )
        if attachment_inputs is not None:
            cfg = dataclasses.replace(cfg, attachment_inputs=attachment_inputs)
    pinned = await worker_attr("_prepare_turn_guardrails")(
        run_id,
        conversation,
        cfg.agent_id,
        cfg.runtime_profile,
        resume=moldy_source == "resume",
    )
    if cfg.conversation_gate is not None and cfg.conversation_gate != pinned.conversation_gate:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    cfg = dataclasses.replace(
        cfg,
        guardrail_rules=pinned.rules,
        guardrail_resolved=True,
        tool_risk=pinned.tool_risk,
        legacy_document_approval=pinned.legacy_document_approval,
        conversation_gate=pinned.conversation_gate if cfg.run_path in {"chat", "channel"} else None,
    )
    configure_room_text(cfg)
    room_news = None
    if cfg.room_controls_enabled:
        from app.agent_runtime.room_news_connection import configure_room_news, selected_room_news
        from app.agent_runtime.room_peer_tool import configure_room_peers, peer_target_stamp

        async with _tenant_session(cfg.org_context) as session:
            await configure_room_peers(session, cfg)
            await configure_room_news(session, cfg)
        room_news = selected_room_news(cfg.tools_config)
    transition = _transition_to_running
    checkpoint_recovery = False
    if isinstance(cfg, AssistantGraphConfig | BuilderGraphConfig | WorkflowEditGraphConfig):
        transition = partial(_transition_to_running, require_owner_fence=True)
    elif (
        settings.chat_run_recovery_enabled
        and moldy_source in {"chat", "start"}
        and cfg.run_path == "chat"
        and cfg.runtime_profile == "standard"
        and not attachment_ids
        and config_transform is None
        and executor_fn is execute_agent_stream_langgraph
        and _ordinary_user_input(input_payload)
    ):
        checkpoint_recovery = cfg.room_execution is None
        transition = partial(
            _transition_to_running,
            recovery_config=cfg,
            recovery_model_attempt_limit=(
                configured_attempts(cfg.middleware_configs) if tracks_recovery_budget(cfg) else None
            ),
        )

    if any(t.get("profile_id") for t in cfg.tools_config):
        transition = partial(transition, connection_tools=cfg.tools_config)
    if cfg.connection_skipped:
        transition = partial(transition, connection_skipped=cfg.connection_skipped)
    if cfg.room_controls_enabled:
        transition = partial(
            transition,
            room_clock_id=selected_clock_id(cfg.tools_config),
            room_news=room_news,
            room_peer_stamp=peer_target_stamp(cfg.org_context.tenant_id, cfg.room_peer_targets),
        )
    with conversation_trace_scope(cfg, source=moldy_source):
        start = await prepared_start.start_owned_run(
            target,
            prepared_start.OwnedRunInputs(
                cfg,
                user,
                input_payload,
                executor_fn,
                config_transform,
                checkpoint_recovery=checkpoint_recovery,
                moldy_source=moldy_source,
            ),
            worker_instance_id=worker_instance_id,
            started_at=started_at,
            transition=transition,
        )
    return start, start.cfg or cfg, input_payload
