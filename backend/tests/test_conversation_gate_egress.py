from __future__ import annotations

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest

from app.agent_runtime.ag_ui_visibility import ChildVisibility
from app.agent_runtime.memory_paths import RunPath
from app.agent_runtime.protocol_events import StoredProtocolEvent, stored_protocol_event
from app.authz.org_context import OrgContext
from app.conversation_gate import egress
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.egress import protect_recipient_frame, protect_storage_event
from app.conversation_gate.policy import GatePolicy
from app.exceptions import NotFoundError
from app.models.conversation_run import ConversationRun
from app.services.ag_ui_read_cursor import CursorScope
from app.services.ag_ui_read_target import ReadTarget

pytestmark = pytest.mark.asyncio
Turn = tuple[ConversationRun, OrgContext, GatePolicy]


@pytest.fixture
def turn() -> Turn:
    context = OrgContext(org_id=uuid4(), tenant_id=uuid4(), user_id=uuid4())
    run = ConversationRun(
        id=uuid4(),
        conversation_id=uuid4(),
        tenant_id=context.tenant_id,
        org_id=context.org_id,
        user_id=context.user_id,
    )
    policy = GatePolicy(tenant_id=context.tenant_id, mode="enforce")
    return run, context, policy


def _event(run: ConversationRun, data: object, *, method: str = "messages") -> StoredProtocolEvent:
    return stored_protocol_event(
        method=method, seq=2, run_id=str(run.id), thread_id=str(run.conversation_id), data=data
    )


def _target(run: ConversationRun) -> ReadTarget:
    scope = CursorScope(str(run.conversation_id), "public", str(run.id), "v1", None)
    return ReadTarget(
        public_id="public",
        run=run,
        input_id=None,
        input_status=None,
        position=None,
        revision=None,
        version="v1",
        parent_public_id=None,
        scope=scope,
        visibility=ChildVisibility(False, frozenset(), frozenset()),
        artifacts=frozenset(),
    )


@pytest.mark.parametrize("path", ["chat", "channel"])
async def test_storage_checks_complete_message_and_keeps_usage(turn: Turn, path: RunPath) -> None:
    run, _, policy = turn
    body = "Gate sample: example@invalid.test"
    usage = {"input_tokens": 13, "output_tokens": 5, "total_tokens": 18}
    event = _event(
        run, {"type": "ai", "id": "assistant-1", "content": body, "usage_metadata": usage}
    )

    stored = await protect_storage_event(event, policy=policy, run=run, run_path=path)

    assert "example@invalid.test" not in stored["data"]["content"]
    assert stored["data"]["usage_metadata"] == usage
    assert stored["data"]["id"] == "assistant-1"
    assert event["data"]["content"] == body
    assert stored["seq"] == event["seq"]


@pytest.mark.parametrize(
    ("method", "data"),
    [
        ("custom", {"name": "other", "payload": {"extra": "sample"}}),
        ("updates", {"model": {"files": {"name": "sample"}}}),
        ("tools", {"event": "tool-started", "input": {"email": "sample"}}),
        ("input.requested", {"payload": {"action_requests": []}}),
        (
            "messages",
            {"event": "content-block-delta", "delta": {"type": "text-delta", "text": "split"}},
        ),
        (
            "messages",
            {"event": "content-block-finish", "content": {"type": "text", "text": "split"}},
        ),
        ("messages", {"type": "ai", "id": "one", "content": "ok", "secret_extension": "sample"}),
        (
            "messages",
            {
                "type": "ai",
                "id": "one",
                "content": "ok",
                "usage_metadata": {"input_tokens": "sample"},
            },
        ),
    ],
)
async def test_unclassified_fields_and_fragments_are_held(
    turn: Turn, method: str, data: object
) -> None:
    run, _, policy = turn
    event = _event(run, data, method=method)
    with pytest.raises(GateRejected):
        await protect_storage_event(event, policy=policy, run=run, run_path="chat")
    assert await protect_storage_event(event, policy=policy, run=run, run_path="api") is event


async def test_sensitive_identifiers_and_wrong_scope_fail_closed(turn: Turn) -> None:
    run, _, policy = turn
    event = _event(run, {"type": "ai", "id": "sample@invalid.test", "content": "ok"})
    with pytest.raises(GateRejected):
        await protect_storage_event(event, policy=policy, run=run, run_path="chat")
    safe = _event(run, {"type": "ai", "id": "one", "content": "ok"})
    with pytest.raises(GateRejected):
        await protect_storage_event(
            safe, policy=replace(policy, tenant_id=uuid4()), run=run, run_path="chat"
        )


async def test_required_detector_and_event_deadline_never_release_text(
    turn: Turn, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _, policy = turn
    event = _event(run, {"type": "ai", "id": "one", "content": "synthetic"})
    with pytest.raises(GateRejected) as unavailable:
        await protect_storage_event(
            event, policy=replace(policy, required_detector="kr_model"), run=run, run_path="chat"
        )
    assert unavailable.value.reason == GateReason.DETECTOR_UNAVAILABLE

    async def slow_detector(
        policy: GatePolicy, text: str, *, identifier: bool = False, direction: str = "ingress"
    ) -> str:
        await asyncio.Event().wait()
        return text

    monkeypatch.setattr(egress, "inspect_text", slow_detector)
    monkeypatch.setattr(egress, "INSPECTION_TIMEOUT_SECONDS", 0.01)
    with pytest.raises(GateRejected) as timed_out:
        await protect_storage_event(event, policy=policy, run=run, run_path="chat")
    assert timed_out.value.reason == GateReason.TIMEOUT


async def test_current_reader_policy_applies_to_stored_message_and_binds_its_owner(
    turn: Turn,
) -> None:
    run, context, policy = turn
    target = _target(run)
    body = "Replayed message from example@invalid.test"
    source = _event(run, {"type": "ai", "id": "message-1", "content": body})
    frame = {"type": "TEXT_MESSAGE_CONTENT", "messageId": "message-1", "delta": body}
    safe = await protect_recipient_frame(
        frame, source=source, context=context, target=target, policy=policy
    )
    assert "example@invalid.test" not in safe["delta"]
    assert frame["delta"] == body
    with pytest.raises(GateRejected):
        await protect_recipient_frame(
            frame,
            source=source,
            context=context,
            target=target,
            policy=replace(policy, action="block"),
        )
    with pytest.raises(NotFoundError):
        await protect_recipient_frame(
            frame,
            source=source,
            context=replace(context, user_id=uuid4()),
            target=target,
            policy=policy,
        )

    for invalid in (
        {**frame, "delta": "Replayed"},
        {**frame, "messageId": "different"},
        {**frame, "subagentRunId": "child"},
    ):
        with pytest.raises(GateRejected):
            await protect_recipient_frame(
                invalid, source=source, context=context, target=target, policy=policy
            )
