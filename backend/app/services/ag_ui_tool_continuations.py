"""Recover the issuer of an outstanding tool call across an admitted human continuation."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.ag_ui_v1 import AgUiV1Projector
from app.agent_runtime.ag_ui_v1_issuance import ToolContinuation
from app.agent_runtime.ag_ui_visibility import ChildVisibility
from app.agent_runtime.chat_steer_checkpoint import run_checkpoint_for_steers
from app.agent_runtime.conversation_checkpointer import loaded_conversation_checkpointer
from app.agent_runtime.protocol_events import protocol_interrupts_from_event
from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import withdrawn_by
from app.exceptions import AppError
from app.models.approval_request import ApprovalRequest
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.services.ag_ui_commands import PROJECTION_VERSION, load_run_identities
from app.services.ag_ui_journal import read_journal_page
from app.services.ag_ui_read_access import load_child_visibility, require_read_run
from app.services.ag_ui_read_pending import constrain_legacy_child_visibility
from app.services.ag_ui_tool_continuation_cache import (
    ContinuationCache,
    IssuanceScope,
    committed_source_digest,
    redaction_digest,
)
from app.services.chat.secrets import collect_conversation_secret_values
from app.services.returned_turns import TeamCheck
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY


@dataclass(frozen=True, slots=True)
class _Predecessor:
    run: ConversationRun
    public_id: str
    checkpoint_id: str
    interrupt_id: str
    visibility: ChildVisibility


def _root_id(config: RunnableConfig | None, thread: str) -> str | None:
    values = (config or {}).get("configurable", {})
    ident = values.get("checkpoint_id")
    if values.get("thread_id") != thread or values.get("checkpoint_ns") != "":
        return None
    return ident if isinstance(ident, str) and ident else None


def _wrote_interrupt(saved: CheckpointTuple, ident: str) -> bool:
    return any(
        getattr(item, "id", None) == ident
        for _, channel, value in saved.pending_writes or ()
        if channel == "__interrupt__" and isinstance(value, (tuple, list))
        for item in value
    )


def _receipt_interrupt(
    child: ConversationRun, parent: ConversationRun, binding: tuple[str, str | None] | None
) -> str | None:
    metadata = child.metadata_json
    if binding is None or not isinstance(metadata, dict):
        return None
    verified = metadata.get("resumed_interrupt_ids")
    if (
        metadata.get("ag_ui_projection_version") == PROJECTION_VERSION
        and metadata.get("parent_run_id") == str(parent.id)
        and isinstance(verified, list)
        and parent.interrupt_id in verified
    ):
        return parent.interrupt_id
    return None


async def _native_resume_edge(
    saver: BaseCheckpointSaver[Any],
    thread: str,
    child: ConversationRun,
    selected: str,
    tenant: UUID,
) -> bool:
    root: RunnableConfig = {"configurable": {"thread_id": thread, "checkpoint_ns": ""}}
    identity = {"moldy_run_id": str(child.id), CHECKPOINT_TENANT_KEY: str(tenant)}
    async for item in saver.alist(root, filter=identity):
        if (
            _root_id(item.config, thread) == item.checkpoint.get("id")
            and all(item.metadata.get(k) == v for k, v in identity.items())
            and _root_id(item.parent_config, thread) == selected
        ):
            return True
    return False


async def _matching_decision(
    db: AsyncSession, context: OrgContext, child: ConversationRun, parent: ConversationRun
) -> bool:
    request = ApprovalRequest
    decisions = (
        await db.execute(
            select(
                request.conversation_id,
                request.agent_id,
                request.org_id,
                request.tenant_id,
                request.subject_user_id,
                request.resumed_run_id,
                request.status,
                request.kind,
            ).where(request.run_id == parent.id)
        )
    ).all()
    return all(
        decision.kind == "tool"
        and decision.status in {"approved", "edited", "rejected", "expired"}
        and (decision.conversation_id, decision.agent_id, decision.resumed_run_id)
        == (child.conversation_id, child.agent_id, child.id)
        and (decision.subject_user_id, decision.org_id, decision.tenant_id)
        == (context.user_id, context.org_id, context.tenant_id)
        for decision in decisions
    )


def _prefix_key(context: OrgContext, run: ConversationRun, checkpoint_id: str | None):
    return (
        context.tenant_id,
        context.org_id,
        context.user_id,
        run.conversation_id,
        run.agent_id,
        run.id,
        run.parent_run_id,
        run.interrupt_id,
        checkpoint_id,
    )


async def _predecessors(
    db: AsyncSession,
    conversation: Conversation,
    context: OrgContext,
    run: ConversationRun,
    checkpoint_id: str | None,
    saver: BaseCheckpointSaver[Any],
    prefixes: dict[tuple[object, ...], tuple[ToolContinuation, ...]] | None,
    team: TeamCheck,
) -> tuple[list[_Predecessor], tuple[ToolContinuation, ...]]:
    chain: list[_Predecessor] = []
    seen = {run.id}
    current = run
    thread = str(conversation.id)
    while current.source == "resume" and current.parent_run_id and current.interrupt_id:
        parent = await require_read_run(
            db,
            conversation=conversation,
            context=context,
            run_id=current.parent_run_id,
            team=team,
        )
        if (
            parent.id in seen
            or parent.status != "interrupted"
            or current.agent_id != parent.agent_id
            or current.agent_id != conversation.agent_id
            or not await _matching_decision(db, context, current, parent)
        ):
            break
        identities = await load_run_identities(
            db, context, conversation.id, (current.id, parent.id)
        )
        public_id, _ = identities.get(parent.id, (str(parent.id), None))
        binding = identities.get(current.id)
        if (
            current.id == run.id
            and checkpoint_id is not None
            and (binding is not None and binding[1] != checkpoint_id)
        ):
            break
        saved = await run_checkpoint_for_steers(
            conversation.id, parent.id, saver=saver, tenant_id=context.tenant_id
        )
        if saved is None:
            break
        selected = saved.checkpoint["id"]
        if current.id == run.id and checkpoint_id is not None and selected != checkpoint_id:
            break
        if binding is not None:
            if binding[1] != selected:
                break
        elif not await _native_resume_edge(saver, thread, current, selected, context.tenant_id):
            break
        admitted = _receipt_interrupt(current, parent, binding)
        interrupt_id = admitted or current.interrupt_id
        if admitted is None and not _wrote_interrupt(saved, interrupt_id):
            break
        seen.add(parent.id)
        chain.append(
            _Predecessor(
                parent,
                public_id,
                selected,
                interrupt_id,
                await load_child_visibility(db, conversation, context, parent.id),
            )
        )
        current = parent
        identity = identities.get(parent.id)
        if prefixes and parent.source == "resume":
            pin = identity[1] if identity else (parent.metadata_json or {}).get("checkpoint_id")
            prefix = prefixes.get(
                _prefix_key(context, parent, pin if isinstance(pin, str) else None)
            )
            if prefix is not None:
                return chain, prefix
    return chain, ()


async def _issued(
    db: AsyncSession,
    conversation: Conversation,
    predecessor: _Predecessor,
    seeds: tuple[ToolContinuation, ...],
    secrets: Collection[str],
) -> tuple[ToolContinuation, ...]:
    projector = AgUiV1Projector(
        thread_id=str(conversation.id),
        run_id=predecessor.public_id,
        source_run_id=str(predecessor.run.id),
        child_visibility=predecessor.visibility,
        secret_values=secrets,
        tool_continuations=seeds,
        defer_terminal=True,
    )
    after = 0
    boundary: tuple[str | None, int] | None = None
    witnessed = False
    terminal: str | None = None
    while True:
        page = await read_journal_page(
            db,
            conversation=conversation,
            physical_run_id=predecessor.run.id,
            after=after,
            secret_values=secrets,
            snapshot=True,
        )
        shape = (page.generation, page.high_water)
        if page.gap or not page.entries or boundary is not None and boundary != shape:
            return ()
        boundary = shape
        for entry in page.entries:
            if entry.ordinal != after + 1:
                return ()
            after = entry.ordinal
            for event in entry.events:
                projector.project(event)
                if any(
                    s["id"] == predecessor.interrupt_id
                    for s in protocol_interrupts_from_event(event)
                ):
                    witnessed = True
            if entry.terminal_status is not None:
                terminal = entry.terminal_status
        if not page.has_more:
            if witnessed and terminal == "interrupted" and after == page.high_water:
                return projector.unresolved_tool_calls
            return ()


async def _verified_issuance(
    db: AsyncSession,
    conversation: Conversation,
    context: OrgContext,
    origin: _Predecessor,
    prior: tuple[ToolContinuation, ...],
    secrets: Collection[str],
    redaction: bytes,
    cache: ContinuationCache | None,
) -> tuple[ToolContinuation, ...]:
    if cache is None:
        return await _issued(db, conversation, origin, prior, secrets)
    run = origin.run.id
    digest = await committed_source_digest(db, conversation.id, run)
    visibility = origin.visibility
    if cache.snapshot_prefixes is not None:
        visibility = await constrain_legacy_child_visibility(
            db, conversation, context, origin.run, origin.visibility, cache.non_delegating
        )
    scope = IssuanceScope(
        context.user_id,
        context.tenant_id,
        context.org_id,
        conversation.id,
        origin.public_id,
        origin.interrupt_id,
        visibility,
        digest,
        redaction,
        prior,
    )
    identity = (scope, origin.checkpoint_id, origin.visibility)
    stored = cache.entries.get(run)
    if stored is not None and stored[0] == identity:
        return stored[1]
    replayed = cache.replayed.pop(run, None)
    if replayed is not None and replayed[0] == scope:
        cache.entries[run] = (identity, replayed[1])
        return replayed[1]
    issued = await _issued(db, conversation, origin, prior, secrets)
    if not issued or digest != await committed_source_digest(db, conversation.id, run):
        cache.entries.pop(run, None)
        return ()
    cache.entries[run] = (identity, issued)
    return issued


async def read_tool_continuations(
    db: AsyncSession,
    *,
    conversation: Conversation,
    context: OrgContext,
    run: ConversationRun,
    checkpoint_id: str | None,
    cache: ContinuationCache | None = None,
) -> tuple[ToolContinuation, ...]:
    """Read only public identities issued by the authenticated predecessor chain."""
    if run.source != "resume" or run.parent_run_id is None:
        return ()
    with db.no_autoflush:
        conversation = await require_private_conversation(db, conversation.id, context)
        team = cache.team if cache else TeamCheck()
        run = await require_read_run(
            db, conversation=conversation, context=context, run_id=run.id, team=team
        )
        if conversation.agent_lifecycle_state == "purged":
            return ()
        prefixes = cache.snapshot_prefixes if cache else None
        key = _prefix_key(context, run, checkpoint_id)
        if prefixes is not None and key in prefixes:
            return prefixes[key]
        try:
            saver = await loaded_conversation_checkpointer(
                conversation, context, db=db, without=withdrawn_by(run.metadata_json)
            )
            chain, pending = await _predecessors(
                db, conversation, context, run, checkpoint_id, saver, prefixes, team
            )
        except AppError as error:
            if error.status not in (403, 404):
                raise
            return ()
        except (RuntimeError, ValueError, TypeError, AttributeError):
            return ()
        if not chain:
            return ()
        secrets = cache.snapshot_secrets if cache else None
        if secrets is None:
            secrets = await collect_conversation_secret_values(db, conversation, context)
        redaction = redaction_digest(secrets) if cache else b""
        for origin in reversed(chain):
            pending = await _verified_issuance(
                db, conversation, context, origin, pending, secrets, redaction, cache
            )
        if pending:
            for origin in chain:
                await require_read_run(
                    db, conversation=conversation, context=context, run_id=origin.run.id, team=team
                )
                if (
                    await load_child_visibility(db, conversation, context, origin.run.id)
                    != origin.visibility
                ):
                    return ()
        if prefixes is not None:
            prefixes[key] = pending
        return pending
