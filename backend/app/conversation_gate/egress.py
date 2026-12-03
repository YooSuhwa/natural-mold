"""Storage and reader contracts for complete root assistant messages."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agent_runtime.protocol_events import StoredProtocolEvent
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import INSPECTION_TIMEOUT_SECONDS, inspect_text
from app.conversation_gate.policy import GatePolicy
from app.error_codes import resume_not_found

if TYPE_CHECKING:
    from app.agent_runtime.memory_paths import RunPath
    from app.agent_runtime.runtime_config import AgentConfig
    from app.authz.org_context import OrgContext
    from app.models.conversation_run import ConversationRun
    from app.services.ag_ui_read_target import ReadTarget

_TokenCount = Annotated[int, Field(ge=0, le=(1 << 53) - 1)]


class _OutputFields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class _InputTokenDetails(_OutputFields):
    cache_read: _TokenCount | None = None
    cache_creation: _TokenCount | None = None


class _OutputTokenDetails(_OutputFields):
    reasoning: _TokenCount | None = None


class _Usage(_OutputFields):
    input_tokens: _TokenCount
    output_tokens: _TokenCount
    total_tokens: _TokenCount
    input_token_details: _InputTokenDetails | None = None
    output_token_details: _OutputTokenDetails | None = None


class _CompleteMessage(_OutputFields):
    type: Literal["ai", "AIMessage", "assistant"]
    id: Annotated[str, Field(min_length=1, max_length=200)]
    content: str
    usage_metadata: _Usage | None = None


def protects_storage_path(run_path: str) -> bool:
    """Use the authenticated entry's runtime path, including on resume."""
    return run_path in ("chat", "channel")


def execution_output_policy(cfg: AgentConfig, moldy_source: str) -> GatePolicy | None:
    if cfg.room_text_only and (
        cfg.room_execution is None
        or moldy_source not in {"chat", "start", "resume"}
        or (
            moldy_source == "resume"
            and not (cfg.room_controls_enabled and cfg.room_resume_signature)
        )
        or cfg.run_path != "chat"
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if moldy_source == "api" or not protects_storage_path(cfg.run_path):
        return None
    policy = cfg.conversation_gate
    if policy is None or not policy.project_output:
        return None
    if cfg.org_context.tenant_id != policy.tenant_id:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return policy


async def _complete_message(
    event: StoredProtocolEvent, policy: GatePolicy
) -> tuple[_CompleteMessage, str]:
    if (
        event.keys() != StoredProtocolEvent.__required_keys__
        or event["method"] != "messages"
        or event["namespace"] != []
        or type(event["seq"]) is not int
        or not 0 <= event["seq"] <= (1 << 63) - 1
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    try:
        message = _CompleteMessage.model_validate(event["data"])
    except ValidationError:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None

    # Envelope IDs also reach journals and cursors. A sensitive ID cannot be renamed.
    canonical_id = f"{event['run_id']}:protocol:{event['seq']:08d}"
    identifiers = [event["timestamp"], event["checkpoint_id"], event["checkpoint_ns"], message.id]
    identifiers.extend(
        value for value in (event["id"], event["upstream_event_id"]) if value != canonical_id
    )
    if not event["id"]:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    try:
        async with asyncio.timeout(INSPECTION_TIMEOUT_SECONDS):
            for identifier in identifiers:
                if identifier is not None:
                    if not isinstance(identifier, str) or len(identifier) > 255:
                        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
                    await inspect_text(policy, identifier, identifier=True, direction="egress")
            return message, await inspect_text(policy, message.content, direction="egress")
    except TimeoutError:
        raise GateRejected(GateReason.TIMEOUT) from None


def _matches_run(event: StoredProtocolEvent, run: ConversationRun) -> bool:
    return event.get("run_id") == str(run.id) and event.get("thread_id") == str(run.conversation_id)


async def protect_storage_event(
    event: StoredProtocolEvent, *, run: ConversationRun, run_path: RunPath, policy: GatePolicy
) -> StoredProtocolEvent:
    """Check projected wire data before persistable projection, live delivery and tracing."""
    if not protects_storage_path(run_path):
        return event
    if run.tenant_id != policy.tenant_id or not _matches_run(event, run):
        raise GateRejected(GateReason.STALE_POLICY)
    if policy.mode == "off":
        return event
    snapshot = event.copy()
    message, safe_content = await _complete_message(snapshot, policy)
    data = message.model_dump(exclude_unset=True)
    data["content"] = safe_content
    return {**snapshot, "namespace": [], "data": data}


async def protect_recipient_frame(
    frame: dict[str, Any],
    *,
    source: StoredProtocolEvent,
    context: OrgContext,
    target: ReadTarget,
    policy: GatePolicy,
) -> dict[str, Any]:
    """Apply current web policy after authorized projection and before cursor generation.

    The caller obtains a current authorized read target. Only complete root messages
    have a recipient contract here. A delta must account for the whole source text
    until the stream reader can authenticate and check longer runs of fragments.
    """
    run = target.run
    if (
        run is None
        or (run.user_id, run.org_id, run.tenant_id)
        != (context.user_id, context.org_id, context.tenant_id)
        or not _matches_run(source, run)
        or target.scope.physical_run_id != source["run_id"]
        or target.scope.thread_id != source["thread_id"]
    ):
        raise resume_not_found()
    if policy.tenant_id != context.tenant_id:
        raise GateRejected(GateReason.STALE_POLICY)
    if policy.mode == "off":
        return frame
    visible = frame.copy()
    message, safe_content = await _complete_message(source.copy(), policy)
    if visible.get("messageId") != message.id:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    kind = visible.get("type")
    if kind == "TEXT_MESSAGE_END" and visible.keys() == {"type", "messageId"}:
        return visible
    if (
        kind == "TEXT_MESSAGE_START"
        and visible.keys() == {"type", "messageId", "role"}
        and visible["role"] == "assistant"
    ):
        return visible
    if (
        kind == "TEXT_MESSAGE_CONTENT"
        and visible.keys() == {"type", "messageId", "delta"}
        and visible["delta"] == message.content
    ):
        return {**visible, "delta": safe_content}
    raise GateRejected(GateReason.UNSUPPORTED_FIELD)
