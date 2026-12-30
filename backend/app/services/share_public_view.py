"""Public share read helpers: visible artifacts and traces of a shared snapshot.

Moved out of ``routers/shares.py`` (I-08 file-size split); bodies unchanged. The
helpers look ``chat_service``/``chat_secrets``/``trace_storage`` up as module
attributes, and the router re-exports those modules, so tests patching
``app.routers.shares.<module>.<function>`` still apply.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi.responses import FileResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.message_utils import parse_msg_id
from app.agent_runtime.protocol_egress import project_and_redact_protocol_data
from app.conversation_gate.policy import GatePolicy
from app.credentials import connection_requirements as requirements
from app.error_codes import share_not_found
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent
from app.models.share_link import ShareLink
from app.models.tool_connection_wait import ACTIVE, ToolConnectionWait
from app.schemas.artifact import ArtifactSummary, ArtifactTextContent
from app.schemas.conversation import MessageResponse, MessagesEnvelope, TurnTraceResponse
from app.schemas.share import SharedAgentBrief, SharedConversationView
from app.services import artifact_service, chat_service, share_cache, share_service, trace_storage
from app.services.ag_ui_read_target import conversation_output_policy, snapshot_required
from app.services.ag_ui_snapshot import require_snapshot_policy
from app.services.agent_image_paths import visible_agent_image_url
from app.services.artifact_service import ArtifactNotFoundError, is_text_preview_artifact
from app.services.artifacts.content import hwpx_preview
from app.services.chat import secrets as chat_secrets
from app.services.chat.auth_interrupt_cards import is_auth_payload
from app.services.share_service import PublicShare
from app.services.share_snapshot import pinned_tree


def _public_artifact_summary(summary: ArtifactSummary, share_token: str) -> ArtifactSummary:
    base_url = f"/api/shares/{share_token}/artifacts/{summary.id}"
    return summary.model_copy(
        update={
            "url": base_url,
            "preview_url": f"{base_url}/content",
            "download_url": f"{base_url}/download",
        }
    )


async def _load_public_share_messages(
    db: AsyncSession,
    share: PublicShare,
) -> list[MessageResponse]:
    share_token, edition = share.link.share_token, share.link.edition
    cached_envelope = share_cache.get_envelope(share_token, edition)
    if cached_envelope is not None:
        return cached_envelope.messages
    cached_snapshot = share_cache.get_snapshot(share_token, edition)
    if cached_snapshot is not None:
        return cached_snapshot.messages
    return await published_messages(db, share)


async def published_messages(db: AsyncSession, share: PublicShare) -> list[MessageResponse]:
    """The messages of the pinned state. A pin that is gone hides the link, never moves it."""
    tree = await pinned_tree(db, share.link, share.conversation, share.context)
    if tree is None:
        raise share_not_found()
    return await chat_service.list_messages_from_checkpointer(
        db,
        share.conversation,
        user_id=None,
        context=share.context,
        tree=tree,
        audience="viewer",
    )


def _finished_before(trace: MessageEvent, moment: datetime) -> bool:
    """A run that ended after publication also carries what it wrote after publication."""
    ended = trace.completed_at or (trace.updated_at if trace.status == "completed" else None)
    return ended is not None and ended <= moment


def _is_trace_visible_in_share(
    trace: MessageEvent,
    *,
    conversation_id: uuid.UUID,
    visible_message_ids: set[str],
) -> bool:
    linked_message_ids = {str(message_id) for message_id in trace.linked_message_ids or []}
    if linked_message_ids:
        return not linked_message_ids.isdisjoint(visible_message_ids)

    candidate_message_ids = {trace.assistant_msg_id}
    candidate_message_ids.add(str(parse_msg_id(trace.assistant_msg_id, conversation_id, 0)))
    return not candidate_message_ids.isdisjoint(visible_message_ids)


def _public_share_trace(
    trace: MessageEvent,
    *,
    secret_values: tuple[str, ...] | None = None,
) -> TurnTraceResponse:
    """Copy a persisted trace into its anonymous-public representation."""
    return TurnTraceResponse(
        assistant_msg_id=trace.assistant_msg_id,
        events=project_and_redact_protocol_data(
            "share_traces",
            trace.events or [],
            secret_values=secret_values,
        ),
        last_event_id=trace.last_event_id,
        linked_message_ids=trace.linked_message_ids,
        created_at=trace.created_at,
        completed_at=trace.completed_at,
    )


def _filter_public_share_traces(
    traces: list[MessageEvent],
    *,
    conversation_id: uuid.UUID,
    messages: list[MessageResponse],
    secret_values: tuple[str, ...] | None = None,
) -> list[TurnTraceResponse]:
    restricted_ids = {str(message.id) for message in messages if message.withhold_public_trace}
    visible_message_ids = {str(message.id) for message in messages} - restricted_ids
    if not visible_message_ids:
        return []
    return [
        _public_share_trace(trace, secret_values=secret_values)
        for trace in traces
        if not _is_trace_visible_in_share(
            trace, conversation_id=conversation_id, visible_message_ids=restricted_ids
        )
        and _is_trace_visible_in_share(
            trace,
            conversation_id=conversation_id,
            visible_message_ids=visible_message_ids,
        )
    ]


async def _list_public_share_visible_artifacts(
    db: AsyncSession,
    share: PublicShare,
) -> list[ArtifactSummary]:
    if await conversation_output_policy(db, share.conversation, share.context) is not None:
        return []
    edition = share.link.edition
    messages = await _load_public_share_messages(db, share)
    visible_message_ids = [
        str(message.id) for message in messages if not message.withhold_public_artifacts
    ]
    if not visible_message_ids:
        return []

    artifacts_by_message_id = await artifact_service.list_conversation_artifacts_by_message_id(
        db,
        context=share.context,
        conversation_id=share.conversation.id,
        pins=share.link.artifact_versions,
        before=share.link.published_at if share.link.artifact_versions is None else None,
    )
    visible_artifacts: list[ArtifactSummary] = []
    seen_artifact_ids: set[str] = set()
    for message_id in visible_message_ids:
        for artifact in artifacts_by_message_id.get(message_id, []):
            artifact_id = str(artifact.id)
            if artifact_id in seen_artifact_ids:
                continue
            seen_artifact_ids.add(artifact_id)
            visible_artifacts.append(artifact)
    await confirm_public_read(db, share, edition, None)
    return visible_artifacts


async def _get_public_share_visible_artifact(
    db: AsyncSession,
    share: PublicShare,
    artifact_id: uuid.UUID,
) -> ArtifactSummary:
    visible_artifacts = await _list_public_share_visible_artifacts(db, share)
    for artifact in visible_artifacts:
        if artifact.id == artifact_id:
            return artifact
    raise ArtifactNotFoundError("artifact not visible in shared snapshot")


def shared_conversation_view(
    link: ShareLink,
    conversation: Conversation,
    agent: Agent,
    messages: list[MessageResponse],
    traces: list[TurnTraceResponse],
) -> SharedConversationView:
    return SharedConversationView(
        share_token=link.share_token,
        conversation_title=link.snapshot_title,
        conversation_created_at=conversation.created_at,
        agent=SharedAgentBrief(
            name=agent.name,
            description=agent.description,
            image_url=visible_agent_image_url(agent),
        ),
        messages=messages,
        traces=traces,
        shared_at=link.published_at,
    )


def _asks_for_connection(event: dict[str, Any]) -> bool:
    if event.get("method") != "input.requested":
        return False
    params = event.get("params")
    data = params.get("data") if isinstance(params, dict) else None
    data = event.get("data") if data is None else data
    return isinstance(data, dict) and is_auth_payload(data.get("payload"))


async def _stopped_in_its_run(
    db: AsyncSession, conversation_id: uuid.UUID, run_id: uuid.UUID
) -> bool:
    trace = await db.scalar(
        select(MessageEvent).where(
            MessageEvent.conversation_id == conversation_id,
            MessageEvent.assistant_msg_id == str(run_id),
        )
    )
    if trace is None:
        return False
    events = await trace_storage.load_events(db, trace)
    return any(_asks_for_connection(event) for event in events)


async def with_connection_stop(
    db: AsyncSession, share: PublicShare, view: SharedConversationView
) -> SharedConversationView:
    """``view`` with this request's connection stop fields (5). They are not cached: they
    can change without the conversation's checkpoint moving, which the share cache follows
    (a request stopped before it ran, a wait that ends), and the card flag may change.

    With the card on, ``connection_stopped`` is set where the private chat shows a card
    for the conversation's latest request: its latest run failed with its connection kept
    (1-5) or is interrupted with an ``auth_required`` ``input.requested`` in its own trace
    (the rule the record applies to a turn, read whether or not a wait was made, so a
    resume run whose trace the record leaves out, linked to no message, counts too), or an
    active wait holds it (start or retry, 2-2, 2-3; checkpoint, 3-1). A later run clears
    it. The anonymous viewer gets the booleans only."""
    if not requirements.card_enabled():
        return view
    conversation_id = share.conversation.id
    held = await db.scalar(
        select(ToolConnectionWait.id)
        .where(
            ToolConnectionWait.conversation_id == conversation_id,
            ToolConnectionWait.status.in_(ACTIVE),
            ToolConnectionWait.created_at <= share.link.published_at,
        )
        .limit(1)
    )
    latest = (
        await db.execute(
            select(ConversationRun.id, ConversationRun.status, ConversationRun.metadata_json)
            .where(
                ConversationRun.conversation_id == conversation_id,
                ConversationRun.created_at <= share.link.published_at,
            )
            .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
            .limit(1)
        )
    ).one_or_none()
    failed_for_connection = (
        latest is not None
        and latest.status == "failed"
        and isinstance(latest.metadata_json, dict)
        and bool(latest.metadata_json.get(requirements.CONNECTION_KEY))
    )
    stopped = (
        held is not None
        or failed_for_connection
        or (
            latest is not None
            and latest.status == "interrupted"
            and await _stopped_in_its_run(db, conversation_id, latest.id)
        )
    )
    return view.model_copy(
        update={
            "connection_stop_notice": True,
            "connection_stopped": stopped,
        }
    )


async def read_public_artifact(
    db: AsyncSession,
    share: PublicShare,
    artifact_id: uuid.UUID,
    *,
    download: bool,
    render_hwpx: bool = False,
) -> ArtifactTextContent | Response:
    """Body of a shared artifact: text preview / inline file, or the download."""
    summary = await _get_public_share_visible_artifact(db, share, artifact_id)
    context, conversation = share.context, share.conversation
    if not download and is_text_preview_artifact(summary):
        return await artifact_service.read_artifact_text_content(
            db,
            context=context,
            artifact_id=artifact_id,
            conversation_id=conversation.id,
            version_id=summary.version_id,
        )
    _, version, path = await artifact_service.get_artifact_download_path(
        db,
        context=context,
        artifact_id=summary.id,
        conversation_id=conversation.id,
        version_id=summary.version_id,
    )
    if not download:
        if render_hwpx:
            preview = await hwpx_preview(context, summary, path, version.object_key)
            if preview is not None:
                return preview
        return FileResponse(
            path,
            media_type=summary.mime_type,
            headers={"Cache-Control": "private, no-store"},
        )
    return FileResponse(
        path,
        filename=summary.display_name,
        media_type=summary.mime_type,
        headers={"Cache-Control": "private, no-store"},
    )


async def require_public_share(db: AsyncSession, share_token: str) -> PublicShare:
    bundle = await share_service.load_share_with_conversation_and_agent(db, share_token)
    if bundle is None:
        raise share_not_found()
    return bundle


async def confirm_public_read(
    db: AsyncSession, share: PublicShare, edition: str, policy: GatePolicy | None
) -> None:
    """Do not publish a result assembled across revocation, a new snapshot or a policy edit."""
    current = await require_public_share(db, share.link.share_token)
    if current.link.edition != edition:
        raise snapshot_required()
    await require_snapshot_policy(
        db,
        current.conversation,
        current.context,
        version=policy.version if policy else None,
        selected_checkpoint=current.conversation.active_branch_checkpoint_id,
    )


async def build_public_snapshot(db: AsyncSession, share: PublicShare) -> SharedConversationView:
    context, conversation = share.context, share.conversation
    messages = await published_messages(db, share)
    secrets = tuple(
        await chat_secrets.collect_conversation_secret_values(db, conversation, context)
    )
    traces = _filter_public_share_traces(
        [
            trace
            for trace in await trace_storage.get_traces_for_conversation(db, conversation.id)
            if _finished_before(trace, share.link.published_at)
        ],
        conversation_id=conversation.id,
        messages=messages,
        secret_values=secrets,
    )
    return shared_conversation_view(share.link, conversation, share.agent, messages, traces)


async def build_public_envelope(db: AsyncSession, share: PublicShare) -> MessagesEnvelope:
    return MessagesEnvelope(
        messages=await published_messages(db, share),
        active_tip_message_id=None,
        active_checkpoint_id=share.link.checkpoint_id,
    )
