"""Current recipient policy covers both historical pages and attested progressive output."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import meteorjson
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.ag_ui_v1_children import public_subagent_id
from app.agent_runtime.ag_ui_v1_issuance import public_tool_call_id, public_tool_result_id
from app.agent_runtime.ag_ui_visibility import ChildVisibility
from app.agent_runtime.protocol_events import stored_protocol_event
from app.conversation_gate import publication
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.exceptions import ConflictError
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent
from app.models.organization import Tenant
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services.ag_ui_journal import JournalEntry, JournalPage, _entry
from app.services.ag_ui_read_cursor import CursorScope, parse_cursor
from app.services.ag_ui_read_pending import CurrentReadInterrupts
from app.services.ag_ui_read_projection import CommittedProjection, FrameBatch
from app.services.ag_ui_read_target import ReadTarget
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES
from tests.authz.test_child_task_authorization import ChildCase
from tests.authz.test_child_task_authorization import child_case as child_case
from tests.test_ag_ui_read_scope_refresh import CALL, CHILD, LiveTurn

pytestmark = pytest.mark.asyncio

_TENANT = UUID("aa000000-aaaa-4000-aaaa-000000000001")
_RUN = UUID("aa000000-aaaa-4000-aaaa-000000000002")
_THREAD = UUID("aa000000-aaaa-4000-aaaa-000000000003")
_MESSAGE = "message-one"


def _target(policy: GatePolicy, pin: GatePolicy | None) -> ReadTarget:
    run = ConversationRun(
        id=_RUN,
        conversation_id=_THREAD,
        tenant_id=_TENANT,
        started_at=datetime.now(UTC),
        status="running",
        metadata_json={"guardrails": {"conversation_gate": pin.to_snapshot()}} if pin else {},
    )
    return ReadTarget(
        public_id=str(_RUN),
        run=run,
        input_id=None,
        input_status=None,
        position=None,
        revision=None,
        version="v1",
        parent_public_id=None,
        scope=CursorScope(
            str(_THREAD),
            str(_RUN),
            str(_RUN),
            "v1",
            None,
            output_policy_version=policy.version if policy.mode != "off" else None,
        ),
        visibility=ChildVisibility(False, frozenset(), frozenset()),
        artifacts=frozenset(),
        output_policy=policy,
    )


def _row(
    seq: int,
    data: dict[str, Any],
    *,
    method: str = "messages",
    stamp: str | None = None,
    source_id: str | None = None,
    namespace: tuple[str, ...] = (),
) -> JournalEntry:
    source_id = source_id or f"source-{seq}"
    raw: dict[str, Any] = dict(
        stored_protocol_event(
            run_id=str(_RUN),
            thread_id=str(_THREAD),
            seq=seq,
            method=method,
            data=data,
            namespace=list(namespace),
            id=source_id,
            event_id=source_id,
        )
    )
    if stamp:
        raw["conversation_gate_version"] = stamp
    record = MessageEvent(conversation_id=_THREAD, assistant_msg_id=str(_RUN))
    row = _entry(record, raw, seq, (), None)
    assert row is not None
    return row


def _delta(seq: int, text: str, stamp: str | None = None) -> JournalEntry:
    return _row(seq, {"id": _MESSAGE, "type": "AIMessageChunk", "content": text}, stamp=stamp)


async def _fold(
    projection: CommittedProjection, target: ReadTarget, *rows: JournalEntry
) -> FrameBatch:
    page = JournalPage("generation", rows, False, False, "streaming", rows[-1].ordinal)
    return await projection.fold(target, page, CurrentReadInterrupts())


def _text(batch: FrameBatch) -> str:
    return "".join(
        frame.event["delta"]
        for frame in batch.frames
        if frame.event["type"] == "TEXT_MESSAGE_CONTENT"
    )


@pytest.mark.parametrize("provenance", ["missing-row-stamp", "missing-pin", "changed-policy"])
async def test_cross_page_historical_text_is_checked_before_prefix_and_cursor(
    provenance: str,
) -> None:
    policy = GatePolicy(_TENANT, "enforce")
    older = replace(policy, tenant_etag="older")
    pin = {"missing-row-stamp": policy, "missing-pin": None, "changed-policy": older}[provenance]
    stamp = {
        "missing-row-stamp": None,
        "missing-pin": policy.version,
        "changed-policy": older.version,
    }[provenance]

    async def replay(local: str) -> tuple[str, list[tuple[str, dict[str, Any]]]]:
        target = _target(policy, pin)
        projection = CommittedProjection(target, ())
        first = await _fold(projection, target, _delta(1, f"Send to {local}@", stamp))
        second = await _fold(projection, target, _delta(2, "example.org tomorrow.", stamp))
        assert not _text(first) and not _text(second)
        assert first.frames[0].event["type"] == "RUN_STARTED"
        assert target.run is not None
        target.run.status = "completed"
        last = await _fold(
            projection,
            target,
            _row(3, {"event": "message-finish", "id": _MESSAGE}, stamp=stamp),
            _row(4, {"event": "completed"}, method="lifecycle", stamp=stamp),
        )
        assert _text(last).startswith("Send to ") and _text(last).endswith(" tomorrow.")
        assert last.terminal and last.frames[-1].event["type"] == "RUN_FINISHED"
        frames = first.frames + second.frames + last.frames
        assert all(frame.matches(parse_cursor(frame.id, target.scope)) for frame in frames)
        events = [(f.id, f.event) for f in frames]
        for fragment in (local.encode(), b"example.org"):
            assert fragment not in meteorjson.dumps(events)
        return projection.prefix_digest.hexdigest(), events

    assert await replay("synthetic.alice") == await replay("synthetic.betty")


async def test_stamped_pinned_blocks_remain_progressive_and_preserve_measured_usage() -> None:
    policy = GatePolicy(_TENANT, "enforce")
    target = _target(policy, policy)
    projection = CommittedProjection(target, ())
    first = await _fold(projection, target, _delta(1, "First checked sentence. ", policy.version))
    assert _text(first) == "First checked sentence. "
    assert _text(await _fold(projection, target, _delta(2, "Second.", policy.version))) == "Second."
    assert target.run is not None
    target.run.status = "completed"
    measured = {
        "prompt_tokens": 8,
        "completion_tokens": 3,
        "ttft_ms": 123.5,
        "generation_ms": 47,
        "tokens_per_second": 52.3,
        "estimated_cost": 0.001,
    }
    last = await _fold(
        projection,
        target,
        _row(
            3,
            {
                "id": _MESSAGE,
                "event": "message-finish",
                "usage_metadata": {"input_tokens": 8, "output_tokens": 3},
                "response_metadata": {
                    "model_provider": "provider",
                    "model_name": "synthetic-private-model@example.org",
                },
            },
            stamp=policy.version,
        ),
        _row(
            4,
            {
                "name": "usage",
                "payload": {
                    "run_id": str(_RUN),
                    "assistant_msg_id": _MESSAGE,
                    **measured,
                    "note": "synthetic-private-note",
                },
            },
            method="custom",
            source_id="source-3:usage",
            stamp=policy.version,
        ),
        _row(
            5,
            {"todos": [{"id": "todo-a", "content": "synthetic-private-task", "status": "pending"}]},
            method="values",
        ),
        _row(6, {"event": "completed"}, method="lifecycle", stamp=policy.version),
    )
    frames = [frame.event for frame in last.frames]
    (usage,) = [e["content"] for e in frames if e.get("activityType") == "moldy.usage"]
    assert usage["public_message_id"] == usage["assistant_msg_id"] == _MESSAGE
    assert usage["run_id"] == str(_RUN)
    assert {key: usage[key] for key in measured} == measured
    assert last.terminal
    (terminal_usage,) = last.frames[-1].event["usage"]
    assert terminal_usage["totalTokens"] == 11 and terminal_usage["provider"] == "provider"
    assert "model" not in terminal_usage
    assert b"synthetic-private" not in meteorjson.dumps(frames)


async def test_unknown_terminal_code_and_unfinished_historical_text_stay_private() -> None:
    policy = GatePolicy(_TENANT, "enforce")
    target = _target(policy, None)
    projection = CommittedProjection(target, ())
    await _fold(projection, target, _delta(1, "unclosed-private-fragment"))
    assert target.run is not None
    target.run.status = "failed"
    target.run.error_code = "private-failure@example.test"
    batch = await _fold(projection, target, _row(2, {"event": "failed"}, method="lifecycle"))
    assert batch.terminal and batch.frames[-1].event["type"] == "RUN_ERROR"
    assert b"private" not in meteorjson.dumps([frame.event for frame in batch.frames])


async def test_blocking_policy_exposes_no_detected_message_or_developer_error() -> None:
    policy = GatePolicy(_TENANT, "enforce", action="block")
    target = _target(policy, None)
    projection = CommittedProjection(target, ())
    with pytest.raises(GateRejected) as rejected:
        await _fold(
            projection,
            target,
            _row(
                1,
                {"id": _MESSAGE, "type": "ai", "content": "contact synthetic.private@example.test"},
            ),
        )
    assert rejected.value.reason == GateReason.POLICY_BLOCKED
    assert "synthetic.private" not in str(rejected.value)


async def test_redacting_policy_refuses_a_sensitive_public_message_identifier() -> None:
    policy = GatePolicy(_TENANT, "enforce")
    target = _target(policy, None)
    projection = CommittedProjection(target, ())
    with pytest.raises(GateRejected) as rejected:
        await _fold(
            projection,
            target,
            _row(1, {"id": "private-identifier@example.org", "type": "ai", "content": "Checked."}),
        )
    assert rejected.value.reason == GateReason.POLICY_BLOCKED
    assert "private-identifier" not in str(rejected.value)


async def test_historical_size_limit_counts_utf8_bytes_across_journal_pages() -> None:
    target = _target(GatePolicy(_TENANT, "enforce"), None)
    projection = CommittedProjection(target, ())
    partial = "가" * (MAX_QUEUE_INPUT_BYTES // len("가".encode()))
    first = await _fold(projection, target, _delta(1, partial))
    assert not _text(first)
    with pytest.raises(GateRejected) as rejected:
        await _fold(projection, target, _delta(2, "나"))
    assert rejected.value.reason == GateReason.LIMIT_EXCEEDED


async def test_empty_poll_discards_historical_text_after_hold_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(publication, "_PENDING_SECONDS", 0.001)
    target = _target(GatePolicy(_TENANT, "enforce"), None)
    projection = CommittedProjection(target, ())
    first = await _fold(projection, target, _delta(1, "unclosed-private-fragment"))
    assert not _text(first)
    await asyncio.sleep(0.01)
    empty = JournalPage("generation", (), False, False, "streaming", 1)
    with pytest.raises(GateRejected) as rejected:
        await projection.fold(target, empty, CurrentReadInterrupts())
    assert rejected.value.reason == GateReason.TIMEOUT
    assert "private-fragment" not in str(rejected.value)


async def test_recipient_rejects_reopening_an_already_published_sdk_message() -> None:
    target = _target(GatePolicy(_TENANT, "enforce"), None)
    projection = CommittedProjection(target, ())
    first = await _fold(
        projection,
        target,
        _delta(1, "user@"),
        _row(2, {"event": "message-finish", "id": _MESSAGE}),
    )
    assert _text(first) == "user@"
    with pytest.raises(GateRejected) as denied:
        await _fold(projection, target, _delta(3, "example.com"))
    assert denied.value.reason == GateReason.UNSUPPORTED_FIELD


async def test_disabled_policy_retains_legacy_progressive_text() -> None:
    target = _target(GatePolicy(_TENANT, "off"), None)
    projection = CommittedProjection(target, ())
    first = await _fold(projection, target, _delta(1, "original.partial@"))
    assert _text(first) == "original.partial@"
    assert _text(await _fold(projection, target, _delta(2, "example.test"))) == "example.test"


async def test_strict_replay_scopes_text_and_usage_to_each_authorized_child() -> None:
    policy = GatePolicy(_TENANT, "enforce")
    first, second, hidden = ("task:first",), ("task:second",), ("task:unbound",)
    public_names = {
        scope: public_subagent_id(str(_THREAD), scope) for scope in (first, second, hidden)
    }
    visibility = ChildVisibility(
        False,
        frozenset({"call-a", "call-b"}),
        frozenset({first, second}),
        frozenset({("call-a", first, "task-a"), ("call-b", second, "task-b")}),
    )
    target = replace(_target(policy, None), visibility=visibility)
    projection = CommittedProjection(target, ())
    rows = []

    def add(
        ns: tuple[str, ...], method: str, data: dict[str, Any], source_id: str | None = None
    ) -> None:
        rows.append(_row(len(rows) + 1, data, method=method, namespace=ns, source_id=source_id))

    for namespace in (first, second, hidden):
        add(namespace, "lifecycle", {"event": "started", "name": "internal-name@example.org"})
    turns = [((), "Root", 3), (first, "Alpha", 7), (hidden, "Unbound", 1234), (second, "Beta", 11)]
    for namespace, label, _ in turns:
        add(
            namespace,
            "messages",
            {"type": "AIMessageChunk", "id": _MESSAGE, "content": f"{label}: sensitive-{label}@"},
        )
    first_batch = await _fold(projection, target, *rows)
    assert not _text(first_batch)
    split = len(rows)
    for namespace, label, tokens in turns:
        add(
            namespace,
            "messages",
            {"type": "AIMessageChunk", "id": _MESSAGE, "content": "example.org!"},
        )
        source = f"measured-{label}"
        add(
            namespace,
            "messages",
            {
                "event": "message-finish",
                "id": _MESSAGE,
                "usage_metadata": {
                    "input_tokens": tokens,
                    "output_tokens": 2,
                },
            },
            source,
        )
        add(
            namespace,
            "custom",
            {
                "name": "usage",
                "payload": {
                    "run_id": str(_RUN),
                    "assistant_msg_id": _MESSAGE,
                    "prompt_tokens": tokens,
                    "completion_tokens": 2,
                    "ttft_ms": 20 + tokens,
                },
            },
            f"{source}:usage",
        )
    for namespace in (first, second, hidden):
        add(
            namespace,
            "lifecycle",
            {
                "event": "failed" if namespace == second else "completed",
                "error": "unreviewed-child-diagnostic",
            },
        )
    add((), "lifecycle", {"event": "completed"})
    assert target.run is not None
    target.run.status = "completed"
    target.run.completed_at = datetime.now(UTC)
    with pytest.raises(ConflictError):
        await _fold(CommittedProjection(target, ()), target, *rows)
    page = JournalPage(
        "generation", tuple(rows[split:]), False, False, "streaming", rows[-1].ordinal
    )
    outcomes = CurrentReadInterrupts(child_terminal_statuses={first: "completed", second: "failed"})
    last = await projection.fold(target, page, outcomes)
    frames = [frame.event for frame in first_batch.frames + last.frames]
    body = meteorjson.dumps(frames)
    for value in ("sensitive-", "example.org", "unreviewed-child", "Unbound", public_names[hidden]):
        assert value.encode() not in body
    assert last.terminal and frames[-1]["type"] == "RUN_FINISHED"
    assert "usage" not in frames[-1]
    started = [e["subagentRunId"] for e in frames if e["type"] == "SUBAGENT_STARTED"]
    assert started == [public_names[first], public_names[second]]
    assert [
        (e["type"], e["subagentRunId"])
        for e in frames
        if e["type"] in {"SUBAGENT_FINISHED", "SUBAGENT_ERROR"}
    ] == [
        ("SUBAGENT_FINISHED", public_names[first]),
        ("SUBAGENT_ERROR", public_names[second]),
    ]
    owners = (
        (None, "Root", 3),
        (public_names[first], "Alpha", 7),
        (public_names[second], "Beta", 11),
    )
    message_ids = set()
    for owner, label, tokens in owners:
        own = [e for e in frames if e.get("subagentRunId") == owner]
        (start,) = [e for e in own if e["type"] == "TEXT_MESSAGE_START"]
        (content,) = [e for e in own if e["type"] == "TEXT_MESSAGE_CONTENT"]
        (end,) = [e for e in own if e["type"] == "TEXT_MESSAGE_END"]
        assert start["messageId"] == content["messageId"] == end["messageId"]
        assert content["delta"].startswith(f"{label}: ") and content["delta"].endswith("!")
        message_ids.add(start["messageId"])
        (usage,) = [e["content"] for e in own if e.get("activityType") == "moldy.usage"]
        assert usage["assistant_msg_id"] == usage["public_message_id"] == start["messageId"]
        assert usage["prompt_tokens"] == tokens and usage["ttft_ms"] == 20 + tokens
    assert len(message_ids) == len(owners)


async def test_failed_child_discards_its_incomplete_historical_text_on_parent_success() -> None:
    child = ("task:failed",)
    target = replace(
        _target(GatePolicy(_TENANT, "enforce"), None),
        visibility=ChildVisibility(False, frozenset(), frozenset({child})),
    )
    projection = CommittedProjection(target, ())
    early = await _fold(
        projection,
        target,
        _row(
            1,
            {
                "type": "AIMessageChunk",
                "id": _MESSAGE,
                "content": "never disclose unfinished fragment",
            },
            namespace=child,
        ),
    )
    assert not _text(early)
    assert target.run is not None
    target.run.status = "completed"
    final = await _fold(
        projection,
        target,
        _row(2, {"event": "failed"}, method="lifecycle", namespace=child),
        _row(3, {"event": "completed"}, method="lifecycle"),
    )
    assert any(frame.event["type"] == "SUBAGENT_ERROR" for frame in final.frames)
    assert final.terminal and final.frames[-1].event["type"] == "RUN_FINISHED"
    assert not _text(final)


async def test_persisted_delegation_replays_checked_tool_and_child_links_without_payloads(
    db: AsyncSession, child_case: ChildCase
) -> None:
    turn = LiveTurn(db, child_case)
    await turn.grant_child()
    issued, opened, answer, closed = turn.child_events()
    issued["data"]["tool_calls"][0]["args"] = {"description": "private-tool-description"}
    opened["data"]["name"] = "private-child-name"
    result = turn.event(
        "tools",
        {
            "event": "tool-finished",
            "tool_call_id": CALL,
            "name": "task",
            "content": "private-tool-result",
        },
    )
    await turn.append(issued, opened, answer, closed, result)
    await turn.finish()
    tenant = await db.get(Tenant, child_case.graph.context.tenant_id)
    assert tenant is not None
    tenant.settings = {
        **(tenant.settings or {}),
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce").model_dump(),
        WEB_PUBLISHED_KEY: True,
    }
    await db.commit()

    frames = [event async for event in await turn.attach()]
    assert frames[-1]["type"] == "RUN_FINISHED"
    assert b"private-" not in meteorjson.dumps(frames)
    assert not any(e["type"] == "TOOL_CALL_ARGS" for e in frames)
    call_id = public_tool_call_id(str(child_case.run_id), None, "issuer", CALL)
    child_id = public_subagent_id(str(turn.conversation_id), CHILD)
    (start,) = [e for e in frames if e["type"] == "TOOL_CALL_START"]
    assert start["toolCallId"] == call_id and start["toolCallName"] == "task"
    assert start["parentMessageId"] == "issuer"
    (child,) = [e for e in frames if e["type"] == "SUBAGENT_STARTED"]
    assert child["name"] == "subagent" and child["subagentRunId"] == child_id
    assert (child["parentToolCallId"], child["parentMessageId"]) == (call_id, "issuer")
    assert any(e["type"] == "TOOL_CALL_END" and e["toolCallId"] == call_id for e in frames)
    (output,) = [e for e in frames if e["type"] == "TOOL_CALL_RESULT"]
    assert (output["toolCallId"], output["messageId"]) == (call_id, public_tool_result_id(call_id))
    assert output["role"] == "tool" and output["content"] == ""
