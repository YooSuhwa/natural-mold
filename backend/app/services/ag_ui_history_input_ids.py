"""Prove the origin of AG-UI graph input UUIDs on legacy transcript reads."""

from collections import Counter
from collections.abc import Collection, Sequence
from itertools import batched
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_input_scope import input_bound_to_run
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.schemas.conversation import MessageResponse
from app.schemas.conversation_graph_input import OMITTED_MEDIA_KEY
from app.services.ag_ui_commands import PROJECTION_VERSION
from app.services.ag_ui_start_input import OMITTED_MEDIA_SUFFIX, web_request_id


async def verified_transcript_input_ids(
    db: AsyncSession,
    conversation_id: UUID,
    context: OrgContext,
    messages: Sequence[MessageResponse],
) -> set[str]:
    """Match a unique displayed root user message to its original claimed web receipt."""
    counts = Counter(row.id for row in messages)
    candidates = {
        row.id: row.content
        for row in messages
        if row.conversation_id == conversation_id
        and row.role == "user"
        and not row.is_steer
        and counts[row.id] == 1
        and row.id.version == 5
        and row.runtime_message_id == str(row.id)
    }
    verified = await _verified_inputs(db, conversation_id, context, candidates, contents=candidates)
    steers = {
        str(row.id)
        for row in messages
        if row.conversation_id == conversation_id
        and row.role == "user"
        and row.is_steer
        and counts[row.id] == 1
        and row.id.version == 5
        and row.runtime_message_id == str(row.id)
    }
    return verified | await verified_steer_ids(db, context, conversation_id, steers)


async def verified_retained_question_ids(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    questions: Sequence[tuple[str, UUID, str]],
) -> set[str]:
    counts = Counter(ident for ident, _, _ in questions)
    owners: dict[UUID, UUID] = {}
    contents: dict[UUID, str] = {}
    for ident, owner, text in questions:
        try:
            value = UUID(ident)
        except ValueError:
            continue
        if value.version == 5 and str(value) == ident and counts[ident] == 1:
            owners[value] = owner
            contents[value] = text
    if not owners:
        return set()
    return await _verified_inputs(
        db, conversation_id, context, owners, contents=contents, completed=True, owners=owners
    )


async def answers_saved_question(db: AsyncSession, run: ConversationRun) -> bool:
    """Whether this turn repeats a question that the chat had saved, also after an approval."""
    seen: set[UUID] = set()
    while run.source == "resume" and run.parent_run_id and run.id not in seen:
        seen.add(run.id)
        parent = await db.get(ConversationRun, run.parent_run_id)
        if parent is None or (parent.conversation_id, parent.tenant_id) != (
            run.conversation_id,
            run.tenant_id,
        ):
            return False
        run = parent
    return run.source == "regenerate"


async def is_receipted_input(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, value: UUID
) -> bool:
    """Verify a historical physical ID, independently of a claimed message or its metadata."""
    if value.version == 4:
        return await _receipted_return_id(db, context, conversation_id, value)
    if value.version != 5:
        return False
    if await _verified_inputs(db, conversation_id, context, (value,), completed=True):
        return True
    return bool(await verified_steer_ids(db, context, conversation_id, {str(value)}))


async def _receipted_return_id(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, value: UUID
) -> bool:
    """Prove the random inbox ID only. Actual result access is checked separately."""
    from app.conversation_runs.inbox import delivery_id
    from app.conversation_runs.sources import SUBAGENT_RESULT
    from app.models.moldy import MoldyDelivery, MoldyOutbox

    queued, run = ConversationRunInput, ConversationRun
    row = (
        await db.execute(
            select(queued.client_request_id, queued.delivery_key, run.metadata_json)
            .select_from(queued)
            .join(run, input_bound_to_run())
            .join(Conversation, Conversation.id == queued.conversation_id)
            .join(MoldyDelivery, MoldyDelivery.receipt == queued.id)
            .join(MoldyOutbox, MoldyOutbox.id == MoldyDelivery.event_id)
            .where(
                queued.id == value,
                queued.conversation_id == conversation_id,
                queued.source == SUBAGENT_RESULT,
                queued.status == "claimed",
                queued.agent_id == Conversation.agent_id,
                queued.user_id == context.user_id,
                run.source == "chat",
                run.execution_contract_version == 1,
                Conversation.source.in_(("ui", "draft")),
                MoldyOutbox.kind == "task.result",
                MoldyOutbox.source_ref == queued.sender_run_id,
                MoldyDelivery.destination_ref == conversation_id,
                private_scope_predicate(Conversation, context),
                private_scope_predicate(run, context),
                private_scope_predicate(MoldyDelivery, context),
                private_scope_predicate(MoldyOutbox, context),
            )
            .execution_options(autoflush=False)
        )
    ).one_or_none()
    if not row or not row.delivery_key or not isinstance(row.metadata_json, dict):
        return False
    return (
        row.client_request_id == f"inbox:{delivery_id(SUBAGENT_RESULT, row.delivery_key)}"
        and row.metadata_json.get("inbox_source") == SUBAGENT_RESULT
        and row.metadata_json.get("queue_input_id") == str(value)
        and row.metadata_json.get("moldy_result_notice") == str(value)
    )


async def verified_steer_ids(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    candidates: set[str],
) -> set[str]:
    """Only the server-generated message ID of an owned, claimed steer is a runtime ID."""
    from app.agent_runtime.chat_steer_model_delivery import steer_message_id
    from app.models.conversation_run_steer import ConversationRunSteer
    from app.models.web_change_receipt import WebChangeReceipt

    if not candidates:
        return set()
    steer, receipt = ConversationRunSteer, WebChangeReceipt
    query = (
        select(steer.id)
        .join(
            receipt,
            and_(
                receipt.steer_id == steer.id,
                receipt.conversation_id == steer.conversation_id,
                receipt.action_id == steer.web_change_id,
            ),
        )
        .join(Conversation, Conversation.id == steer.conversation_id)
        .where(
            steer.conversation_id == conversation_id,
            steer.delivery_started_at.is_not(None),
            steer.source == "user_steer",
            steer.status.in_(("pending", "applied")),
            receipt.operation.in_(("steer", "apply")),
            Conversation.source.in_(("ui", "draft")),
            private_scope_predicate(Conversation, context),
            private_scope_predicate(steer, context),
            private_scope_predicate(receipt, context),
        )
        .execution_options(autoflush=False)
    )
    return {mid for sid in await db.scalars(query) if (mid := steer_message_id(sid)) in candidates}


async def _verified_inputs(
    db: AsyncSession,
    conversation_id: UUID,
    context: OrgContext,
    candidates: Collection[UUID],
    *,
    contents: dict[UUID, str] | None = None,
    completed: bool = False,
    owners: dict[UUID, UUID] | None = None,
) -> set[str]:
    queued, run, receipt = ConversationRunInput, ConversationRun, AgUiCommandReceipt
    stmt = (
        select(
            queued.id,
            queued.client_request_id,
            queued.input_payload["messages"],
            receipt.public_run_id,
            queued.run_id,
        )
        .select_from(queued)
        .join(run, input_bound_to_run())
        .join(
            receipt,
            and_(receipt.input_id == queued.id, receipt.conversation_id == queued.conversation_id),
        )
        .join(Conversation, Conversation.id == queued.conversation_id)
        .where(
            queued.conversation_id == conversation_id,
            Conversation.source.in_(("ui", "draft")),
            private_scope_predicate(Conversation, context),
            private_scope_predicate(run, context),
            private_scope_predicate(receipt, context),
            receipt.projection_version == PROJECTION_VERSION,
            queued.source == "chat",
            run.source == "chat",
        )
        .execution_options(autoflush=False)
    )
    if completed:
        stmt = stmt.where(queued.status == "claimed", run.status == "completed")
    if owners is not None:
        stmt = stmt.where(
            queued.agent_id == Conversation.agent_id, run.agent_id == Conversation.agent_id
        )
    verified: set[str] = set()
    for page in batched(candidates, 256):
        for ident, request_id, stored, public_run_id, run_id in await db.execute(
            stmt.where(queued.id.in_(page))
        ):
            if owners is not None and owners.get(ident) != run_id:
                continue
            if not isinstance(stored, list) or len(stored) != 1:
                continue
            message = stored[0]
            if (
                not isinstance(message, dict)
                or message.get("id") != str(ident)
                or message.get("role") != "user"
                or (contents is not None and message.get("content") != contents[ident])
                or message.get("subagentRunId") is not None
                or message.get("subagent_run_id") is not None
            ):
                continue
            expected = web_request_id(public_run_id)
            if message.get("additional_kwargs") == {OMITTED_MEDIA_KEY: True}:
                expected += OMITTED_MEDIA_SUFFIX
            if request_id == expected:
                verified.add(str(ident))
    return verified
