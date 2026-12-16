"""Project authorized queue rows for a reader under the current web output policy."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import GatePolicy
from app.conversation_runs.inbox import list_inbox
from app.models.conversation_run_input import ConversationRunInput, JsonValue
from app.schemas.conversation_inbox import ConversationInboxItem
from app.schemas.conversation_run_input import ConversationRunInputResponse
from app.services.ag_ui_read_target import conversation_output_policy
from app.services.tool_connection_wait_queue import queue_connection_waits


async def _visible_text(policy: GatePolicy, text: str, *, identifier: bool = False) -> str | None:
    try:
        return await inspect_text(policy, text, direction="egress", identifier=identifier)
    except GateRejected as exc:
        if exc.reason in {
            GateReason.POLICY_BLOCKED,
            GateReason.UNSUPPORTED_FIELD,
            GateReason.LIMIT_EXCEEDED,
        }:
            return None
        raise


def _complete_input_text(payload: dict[str, JsonValue]) -> str | None:
    messages = payload.get("messages")
    if not isinstance(messages, list) or len(messages) != 1 or not isinstance(messages[0], dict):
        return None
    message = messages[0]
    if (message.get("role") or message.get("type")) not in ("user", "human"):
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    parts: list[str] = []
    for part in content:
        if isinstance(part, str):
            parts.append(part)
        elif isinstance(part, dict) and part.get("type") == "text":
            text = part.get("text")
            if not isinstance(text, str):
                return None
            parts.append(text)
        else:
            return None
    return "".join(parts)


async def _visible_payload(
    policy: GatePolicy, payload: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    content = _complete_input_text(payload)
    visible = await _visible_text(policy, content) if content is not None else None
    if visible is None:
        return {}
    safe_message: dict[str, JsonValue] = {"role": "user", "content": visible}
    messages = payload.get("messages")
    message = messages[0] if isinstance(messages, list) and messages else None
    message_id = message.get("id") if isinstance(message, dict) else None
    if isinstance(message_id, str) and await _visible_text(policy, message_id, identifier=True):
        safe_message["id"] = message_id
    return {"messages": [safe_message]}


async def _read_policy(
    db: AsyncSession, context: OrgContext, conversation_id: UUID
) -> GatePolicy | None:
    conversation = await require_private_conversation(db, conversation_id, context)
    return await conversation_output_policy(db, conversation, context)


async def _recheck_policy(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, policy: GatePolicy
) -> None:
    latest = await _read_policy(db, context, conversation_id)
    if latest is None or latest.version != policy.version:
        raise GateRejected(GateReason.STALE_POLICY)


async def visible_queue_inputs(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    items: Sequence[ConversationRunInput],
) -> list[ConversationRunInputResponse]:
    """Call after committing mutations; list_inputs may still hold a conversation read lock."""
    policy = await _read_policy(db, context, conversation_id)
    rows = [ConversationRunInputResponse.model_validate(item) for item in items]
    waits = await queue_connection_waits(db, [row.id for row in rows if row.status == "pending"])
    for row in rows:
        row.connection_wait = waits.get(row.id)
    if policy is None or policy.mode == "off" or not rows:
        return rows
    await db.rollback()
    for row in rows:
        original = row.input_payload
        row.input_payload = await _visible_payload(policy, original)
        if policy.surface == "web_chat" and row.input_payload:
            from app.conversation_gate.web_content import checked_references
            from app.schemas.chat_resource_context import INTERNAL_RESOURCE_CONTEXT_KEY
            from app.services.chat_resource_context_payload import (
                frozen_resource_context_from_payload,
            )

            if references := frozen_resource_context_from_payload(original):
                row.input_payload[INTERNAL_RESOURCE_CONTEXT_KEY] = await checked_references(
                    policy, references, direction="egress"
                )
            row.attachment_ids = [str(UUID(item)) for item in row.attachment_ids]
        else:
            row.attachment_ids = []
        row.client_request_id = await _visible_text(
            policy, row.client_request_id, identifier=True
        ) or str(row.id)
        row.source = await _visible_text(policy, row.source, identifier=True) or ""
        if row.checkpoint_id:
            row.checkpoint_id = await _visible_text(policy, row.checkpoint_id, identifier=True)

    await _recheck_policy(db, context, conversation_id, policy)
    return rows


async def visible_inbox(
    db: AsyncSession, context: OrgContext, conversation_id: UUID
) -> list[ConversationInboxItem]:
    policy = await _read_policy(db, context, conversation_id)
    if policy is None or policy.mode == "off":
        items = await list_inbox(db, conversation_id, context)
        latest = await _read_policy(db, context, conversation_id)
        if latest is not None and latest.mode != "off":
            raise GateRejected(GateReason.STALE_POLICY)
        return [ConversationInboxItem.model_validate(item) for item in items]
    items = await list_inbox(db, conversation_id, context, input_text=_complete_input_text)
    rows = [ConversationInboxItem.model_validate(item) for item in items]
    await db.rollback()
    for row in rows:
        if row.text is not None:
            row.text = await _visible_text(policy, row.text)
    await _recheck_policy(db, context, conversation_id, policy)
    return rows
