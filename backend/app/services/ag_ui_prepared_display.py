"""Prepare completed root journal display rows once, then prove their scope on reads."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
from collections.abc import Collection, Mapping
from itertools import batched
from uuid import UUID

import meteorjson
from pydantic import BaseModel, ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.database import tenant_session
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent
from app.observability.conversation_privacy import private_chat_diagnostics
from app.security.key_provider import get_keys
from app.services import conversation_stream_service
from app.services.ag_ui_commands import load_public_run_id
from app.services.ag_ui_journal import read_completed_journal_pages
from app.services.ag_ui_read_cursor import InvalidReadCursor, parse_cursor
from app.services.ag_ui_read_target import ReadTarget
from app.services.ag_ui_snapshot_journal import SnapshotRunReplay, replay_snapshot_run
from app.services.ag_ui_snapshot_projection import Row
from app.services.ag_ui_snapshot_targets import load_completed_root_targets
from app.services.chat.secrets import collect_conversation_secret_values

logger = logging.getLogger(__name__)
_VERSION = 1


class _PreparedDisplay(BaseModel):
    version: int
    scope: str
    redaction: str
    trace_revision: str
    cursor: str
    messages: list[Row]
    message_links: dict[str, Row]
    todos: list[Row]


def _redaction_tag(secrets: Collection[str]) -> str:
    values = meteorjson.dumps(sorted(set(secrets)))
    return hmac.new(
        get_keys()[0].raw, b"moldy:ag-ui:prepared-display:v1\0" + values, hashlib.sha256
    ).hexdigest()


async def load_prepared_run_displays(
    db: AsyncSession,
    conversation: Conversation,
    targets: Mapping[UUID, ReadTarget],
    secrets: Collection[str],
) -> dict[UUID, SnapshotRunReplay]:
    """Only reuse a display when the current run, trace, and redaction policy match."""
    targets = {
        ident: target for ident, target in targets.items() if not target.scope.output_policy_version
    }
    if not targets:
        return {}
    result = {}
    tag = _redaction_tag(secrets)
    for page in batched(targets, 128):
        targets_by_id = {str(run_id): targets[run_id] for run_id in page}
        rows = await db.execute(
            select(
                MessageEvent.assistant_msg_id, MessageEvent.updated_at, MessageEvent.ag_ui_display
            ).where(
                MessageEvent.conversation_id == conversation.id,
                MessageEvent.status == "completed",
                MessageEvent.assistant_msg_id.in_(targets_by_id),
                MessageEvent.ag_ui_display.is_not(None),
            )
        )
        for physical, updated, payload in rows:
            target = targets_by_id[physical]
            if target.run is None:
                continue
            try:
                display = _PreparedDisplay.model_validate(payload)
                if (
                    display.version != _VERSION
                    or display.scope != target.scope.fingerprint.hex()
                    or display.redaction != tag
                    or display.trace_revision != updated.isoformat()
                    or parse_cursor(display.cursor, target.scope).kind != "terminal"
                ):
                    continue
            except (ValidationError, InvalidReadCursor):
                continue
            replay = SnapshotRunReplay.from_target(target)
            replay.messages = display.messages
            replay.message_links = display.message_links
            if display.todos:
                replay.todos_by_owner[None] = display.todos
            replay.cursor = display.cursor
            replay.complete = True
            result[target.run.id] = replay
    return result


async def prepare_run_display(
    db: AsyncSession, conversation_id: UUID, run_id: UUID, context: OrgContext
) -> None:
    conversation = await require_private_conversation(db, conversation_id, context)
    run = await db.get(ConversationRun, run_id)
    if run is None or run.conversation_id != conversation.id:
        return
    public_id = await load_public_run_id(db, context, conversation.id, run_id)
    if not public_id:
        return
    targets = await load_completed_root_targets(
        db, conversation, context, (run,), {run_id: public_id}
    )
    if not targets:
        return
    target = targets[run_id]
    if target.scope.output_policy_version:
        return
    trace = (
        await db.execute(
            select(MessageEvent.id, MessageEvent.updated_at).where(
                MessageEvent.conversation_id == conversation.id,
                MessageEvent.assistant_msg_id == str(run_id),
                MessageEvent.status == "completed",
                MessageEvent.ag_ui_display.is_(None),
            )
        )
    ).one_or_none()
    if trace is None:
        return
    secrets = await collect_conversation_secret_values(db, conversation, context)
    pages = await read_completed_journal_pages(
        db, conversation=conversation, physical_run_ids=targets.keys(), secret_values=secrets
    )
    if run_id not in pages:
        return
    replay = await replay_snapshot_run(
        db,
        conversation=conversation,
        context=context,
        run=run,
        public_id=public_id,
        parent_public_id=None,
        secret_values=secrets,
        completed_root=target,
        initial_page=pages[run_id],
    )
    if (
        not replay.complete
        or not replay.cursor
        or replay.subagents
        or replay.root_issuances
        or replay.legacy_users
        or replay.pending_namespaces
        or replay.approval_interrupt_owners
        or replay.unresolved_pending_namespaces
        or any(
            row.get("subagentRunId")
            or row.get("toolCalls")
            or (
                row.get("role") != "assistant"
                and (row.get("role"), row.get("activityType")) != ("activity", "moldy.usage")
            )
            for row in replay.messages
        )
    ):
        return
    display = _PreparedDisplay(
        version=_VERSION,
        scope=target.scope.fingerprint.hex(),
        redaction=_redaction_tag(secrets),
        trace_revision=trace.updated_at.isoformat(),
        cursor=replay.cursor,
        messages=replay.messages,
        message_links=replay.message_links,
        todos=replay.todos_by_owner.get(None, []),
    )
    await db.execute(
        update(MessageEvent)
        .where(
            MessageEvent.id == trace.id,
            MessageEvent.updated_at == trace.updated_at,
            MessageEvent.ag_ui_display.is_(None),
        )
        .values(ag_ui_display=display.model_dump(), updated_at=MessageEvent.updated_at)
    )


async def prepare_run_display_best_effort(
    conversation_id: UUID, run_id: UUID, context: OrgContext | None
) -> None:
    if context is None:
        return
    try:
        async with asyncio.timeout(2):
            async with tenant_session(
                context, maker=conversation_stream_service.async_session
            ) as db:
                await prepare_run_display(db, conversation_id, run_id, context)
                await db.commit()
    except Exception:
        logger.warning(
            "Could not prepare AG-UI display for run %s",
            run_id,
            exc_info=not private_chat_diagnostics(),
        )
