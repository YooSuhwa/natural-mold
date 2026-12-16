"""Apply the current web output policy to anonymous readers of a shared branch."""

import uuid

from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_gate.metadata import VisibleTitles
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.snapshot import protect_transcript
from app.schemas.artifact import ArtifactTextContent
from app.schemas.conversation import MessagesEnvelope
from app.schemas.share import SharedAgentBrief, SharedConversationView
from app.services import conversation_run_service, share_cache
from app.services.ag_ui_history_input_ids import verified_transcript_input_ids
from app.services.ag_ui_read_target import conversation_output_policy
from app.services.chat.secrets import collect_conversation_secret_values
from app.services.share_public_view import (
    build_public_envelope,
    build_public_snapshot,
    confirm_public_read,
    read_public_artifact,
)
from app.services.share_service import PublicShare


async def public_artifact_file(
    db: AsyncSession,
    share: PublicShare,
    artifact_id: uuid.UUID,
    *,
    download: bool,
    render_hwpx: bool = False,
) -> ArtifactTextContent | Response:
    checkpoint = share.conversation.active_branch_checkpoint_id
    result = await read_public_artifact(
        db, share, artifact_id, download=download, render_hwpx=render_hwpx
    )
    await confirm_public_read(db, share, checkpoint, None)
    return result


async def protect_public_messages(
    db: AsyncSession, share: PublicShare, policy: GatePolicy
) -> MessagesEnvelope:
    share_cache.invalidate_token(share.link.share_token)
    envelope = await build_public_envelope(db, share)
    conv, context = share.conversation, share.context
    latest = await conversation_run_service.latest_run_for_conversation(
        db, conversation_id=conv.id, context=context
    )
    if latest is not None and latest.status != "completed":
        envelope.withhold_unfinished_output()
    checkpoints = {envelope.active_checkpoint_id} if envelope.active_checkpoint_id else set()
    for row in envelope.messages:
        if row.branch_checkpoint_id:
            checkpoints.add(row.branch_checkpoint_id)
        checkpoints.update(row.sibling_checkpoint_ids)
    return await protect_transcript(
        envelope,
        policy,
        verified_server_ids={str(conv.id)},
        verified_checkpoint_ids=checkpoints,
        secret_values=await collect_conversation_secret_values(db, conv, context),
        verified_input_ids=await verified_transcript_input_ids(
            db, conv.id, context, envelope.messages
        ),
    )


async def protected_public_snapshot(
    share: PublicShare, envelope: MessagesEnvelope, policy: GatePolicy
) -> SharedConversationView:
    titles = VisibleTitles(policy)
    return SharedConversationView(
        share_token=share.link.share_token,
        conversation_title=await titles.title(share.conversation.title),
        conversation_created_at=share.conversation.created_at,
        agent=SharedAgentBrief(
            name=await titles.title(share.agent.name) or "",
            description=await titles.title(share.agent.description),
        ),
        messages=envelope.messages,
        traces=[],
        shared_at=share.link.created_at,
    )


async def read_public_snapshot(db: AsyncSession, share: PublicShare) -> SharedConversationView:
    token, checkpoint = share.link.share_token, share.conversation.active_branch_checkpoint_id
    policy = await conversation_output_policy(db, share.conversation, share.context)
    if policy is None:
        cached = share_cache.get_snapshot(token, checkpoint)
        if cached is not None:
            return cached
        result = await build_public_snapshot(db, share)
    else:
        envelope = await protect_public_messages(db, share, policy)
        result = await protected_public_snapshot(share, envelope, policy)
    await confirm_public_read(db, share, checkpoint, policy)
    if policy is None:
        share_cache.put_snapshot(token, checkpoint, result)
    return result


async def read_public_envelope(db: AsyncSession, share: PublicShare) -> MessagesEnvelope:
    token, checkpoint = share.link.share_token, share.conversation.active_branch_checkpoint_id
    policy = await conversation_output_policy(db, share.conversation, share.context)
    if policy is None:
        cached = share_cache.get_envelope(token, checkpoint)
        if cached is not None:
            return cached
        result = await build_public_envelope(db, share)
    else:
        result = await protect_public_messages(db, share, policy)
    await confirm_public_read(db, share, checkpoint, policy)
    if policy is None:
        share_cache.put_envelope(token, checkpoint, result)
    return result
