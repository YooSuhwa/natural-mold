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
from app.exceptions import AppError
from app.models.conversation_run_input import ConversationRunInput, JsonValue
from app.models.conversation_run_steer import ConversationRunSteer
from app.schemas.chat_resource_context import FrozenChatResourceContext
from app.schemas.conversation_inbox import ConversationInboxItem
from app.schemas.conversation_run_input import (
    ConversationRunInputResponse,
    QueueFeature,
    QueueSelection,
)
from app.schemas.conversation_run_steer import ConversationRunSteerResponse
from app.services.ag_ui_read_target import conversation_output_policy
from app.services.chat_resource_context_payload import frozen_resource_context_from_payload
from app.services.conversation_run_queue_payload import input_preview
from app.services.queue_result_access import (
    hidden_results,
    queued_skills_readable,
    result_origins,
    unshown_results,
)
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


async def visible_queue_input(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    item: ConversationRunInput,
) -> ConversationRunInputResponse:
    from app.services import conversation_run_queue_service

    rows = await visible_queue_inputs(db, context, conversation_id, [item])
    if not rows:
        raise conversation_run_queue_service.queue_input_not_found()
    return rows[0]


async def _project_queue_choices(
    db: AsyncSession, ctx: OrgContext, cid: UUID, rows: list[ConversationRunInputResponse]
) -> None:
    from app.services.moldy_selections import queue_references

    refs = await queue_references(db, ctx, cid, {row.id for row in rows})
    for row in rows:
        if row.id not in refs:
            continue
        choices = refs[row.id]
        if choices is None or not row.input_payload:
            row.selection_unavailable = True
            row.input_payload = {}
            row.protected_text_actions = []
            row.expected_predecessor_run_id = None
            row.attachment_ids = []
            row.connection_wait = None
        else:
            row.selection_refs = [
                QueueFeature.model_validate(item)
                if item["kind"] == "feature"
                else QueueSelection.model_validate(item)
                for item in choices
            ]
            if row.protected_text_actions:
                row.protected_text_actions = [
                    action for action in row.protected_text_actions if action != "apply"
                ]


async def _project_inbox_choices(
    db: AsyncSession, ctx: OrgContext, cid: UUID, rows: list[ConversationInboxItem]
) -> None:
    from app.services.moldy_selections import queue_references

    refs = await queue_references(db, ctx, cid, {row.id for row in rows if row.kind == "input"})
    for row in rows:
        if row.id in refs and refs[row.id] is None:
            row.text = None


async def _references_readable(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    frozen: FrozenChatResourceContext,
    readable: dict[UUID, bool],
) -> bool:
    for ref in frozen.resources:
        if ref.kind != "conversation":
            continue
        if ref.id not in readable:
            try:
                await require_private_conversation(db, ref.id, context)
            except AppError as exc:
                if exc.status not in (403, 404):
                    raise
                readable[ref.id] = False
            else:
                readable[ref.id] = True
        if not readable[ref.id]:
            return False
    return await queued_skills_readable(db, context, conversation_id, frozen)


async def _project_conversation_references(
    db: AsyncSession, context: OrgContext, rows: list[ConversationRunInputResponse]
) -> None:
    readable: dict[UUID, bool] = {}
    for row in rows:
        frozen = frozen_resource_context_from_payload(row.input_payload)
        if not frozen or await _references_readable(
            db, context, row.conversation_id, frozen, readable
        ):
            continue
        row.input_payload = {}
        row.attachment_ids = []
        row.connection_wait = None
        row.protected_text_actions = []
        row.expected_predecessor_run_id = None


async def visible_queue_inputs(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    items: Sequence[ConversationRunInput],
) -> list[ConversationRunInputResponse]:
    """Call after committing mutations; list_inputs may still hold a conversation read lock."""
    policy = await _read_policy(db, context, conversation_id)
    origins = result_origins(items)
    denied = await hidden_results(db, context, origins)
    items = [item for item in items if item.id not in denied]
    rows = [ConversationRunInputResponse.model_validate(item) for item in items]
    waits = await queue_connection_waits(db, [row.id for row in rows if row.status == "pending"])
    for row in rows:
        row.connection_wait = waits.get(row.id)
    await _queue_capabilities(db, context, conversation_id, items, rows)
    if not rows:
        return rows
    if policy is None or policy.mode == "off":
        await _project_conversation_references(db, context, rows)
        await _project_queue_choices(db, context, conversation_id, rows)
        latest = await _read_policy(db, context, conversation_id)
        if latest is not None and latest.mode != "off":
            raise GateRejected(GateReason.STALE_POLICY)
        denied |= await unshown_results(db, context, conversation_id, origins)
        return [row for row in rows if row.id not in denied]
    await db.rollback()
    for row in rows:
        original = row.input_payload
        row.input_payload = await _visible_payload(policy, original)
        if policy.surface == "web_chat" and row.input_payload:
            from app.conversation_gate.web_content import checked_references
            from app.schemas.chat_resource_context import INTERNAL_RESOURCE_CONTEXT_KEY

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

    await _project_conversation_references(db, context, rows)
    await _project_queue_choices(db, context, conversation_id, rows)
    await _recheck_policy(db, context, conversation_id, policy)
    denied = await hidden_results(db, context, origins)
    denied |= await unshown_results(db, context, conversation_id, origins)
    return [row for row in rows if row.id not in denied]


async def visible_inbox(
    db: AsyncSession, context: OrgContext, conversation_id: UUID
) -> list[ConversationInboxItem]:
    policy = await _read_policy(db, context, conversation_id)
    protected = policy is not None and policy.mode != "off"
    references: dict[UUID, FrozenChatResourceContext] = {}

    def preview(item: ConversationRunInput) -> str | None:
        if frozen := frozen_resource_context_from_payload(item.input_payload):
            references[item.id] = frozen
        return (
            _complete_input_text(item.input_payload)
            if protected
            else input_preview(item.input_payload)
        )

    items = await list_inbox(db, conversation_id, context, input_text=preview)
    origins = result_origins(items)
    denied = await hidden_results(db, context, origins)
    rows = [ConversationInboxItem.model_validate(item) for item in items if item.id not in denied]
    if policy is not None and policy.mode != "off":
        await db.rollback()
        for row in rows:
            if row.text is not None:
                row.text = await _visible_text(policy, row.text)
    readable: dict[UUID, bool] = {}
    for row in rows:
        if (
            row.kind == "input"
            and (frozen := references.get(row.id))
            and not await _references_readable(db, context, conversation_id, frozen, readable)
        ):
            row.text = None
    await _project_inbox_choices(db, context, conversation_id, rows)
    if policy is None or policy.mode == "off":
        latest = await _read_policy(db, context, conversation_id)
        if latest is not None and latest.mode != "off":
            raise GateRejected(GateReason.STALE_POLICY)
    else:
        await _recheck_policy(db, context, conversation_id, policy)
    denied = await hidden_results(db, context, origins)
    denied |= await unshown_results(db, context, conversation_id, origins)
    return [row for row in rows if row.id not in denied]


async def _queue_capabilities(
    db: AsyncSession,
    ctx: OrgContext,
    cid: UUID,
    items: Sequence[ConversationRunInput],
    rows: list[ConversationRunInputResponse],
) -> None:
    from app.config import settings
    from app.feature_settings import CHAT_STEER, MOLDY_MAIN, effective_setting
    from app.schemas.chat_resource_context import INTERNAL_RESOURCE_CONTEXT_KEY
    from app.services.conversation_run_service import get_active_run
    from app.services.moldy_context import is_main_execution

    main = bool(items) and await is_main_execution(db, ctx, cid)
    pending = [
        row
        for item, row in zip(items, rows, strict=True)
        if (main or item.admission_inspection_status == "complete")
        and item.status == "pending"
        and item.source == "chat"
    ]
    if not pending:
        return
    active = await get_active_run(db, conversation_id=cid, context=ctx)
    live = not main or (await effective_setting(db, MOLDY_MAIN, ctx)).value is True
    steering = (
        settings.chat_steer_enabled and (await effective_setting(db, CHAT_STEER, ctx)).value is True
    )
    for row in pending:
        row.protected_text_actions = []
        if (
            not settings.conversation_gate_web_enabled
            or not live
            or row.connection_wait
            or row.attachment_ids
            or INTERNAL_RESOURCE_CONTEXT_KEY in row.input_payload
            or row.checkpoint_id
        ):
            continue
        row.protected_text_actions.append("queue_edit")
        if row.priority < 100:
            row.protected_text_actions.append("promote")
            row.expected_predecessor_run_id = active.id if active else None
            if steering and active:
                row.protected_text_actions.append("apply")


async def visible_steers(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    items: Sequence[ConversationRunSteer | ConversationRunSteerResponse],
) -> list[ConversationRunSteerResponse]:
    policy = await _read_policy(db, context, conversation_id)
    origins = result_origins(item for item in items if isinstance(item, ConversationRunSteer))
    denied = await hidden_results(db, context, origins)
    rows = [
        ConversationRunSteerResponse.model_validate(item) for item in items if item.id not in denied
    ]
    if not policy or policy.mode == "off":
        denied |= await unshown_results(db, context, conversation_id, origins)
        return [row for row in rows if row.id not in denied]
    await db.rollback()
    for row in rows:
        row.text = await _visible_text(policy, row.text) or ""
        row.resources = []
        row.attachment_ids = []
    await _recheck_policy(db, context, conversation_id, policy)
    denied = await hidden_results(db, context, origins)
    denied |= await unshown_results(db, context, conversation_id, origins)
    return [row for row in rows if row.id not in denied]
