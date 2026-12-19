from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

import pytest

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import CompanyMinimum, GatePolicy
from app.conversation_gate.snapshot import protect_snapshot, protect_transcript
from app.schemas.ag_ui_snapshot import AgUiSnapshot
from app.schemas.conversation import MessagesEnvelope

pytestmark = pytest.mark.asyncio


def _public_id(number: int) -> str:
    return f"aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeee{number:x}"


@pytest.fixture
def historical_snapshot() -> AgUiSnapshot:
    thread, run, user, assistant = map(_public_id, range(4))
    stamp = datetime.now(UTC)
    return AgUiSnapshot.model_validate(
        {
            "threadId": thread,
            "messages": [
                {
                    "role": "user",
                    "id": user,
                    "content": [
                        {"type": "text", "text": "Recipient address is splitlocal@"},
                        {"type": "text", "text": "example.net — deliver tomorrow."},
                    ],
                    "metadata": {"private": "unreviewed-metadata"},
                },
                {
                    "role": "assistant",
                    "id": assistant,
                    "content": "Delivery confirmed by dispatcher@example.org.",
                    "name": "unreviewed-author",
                    "encryptedValue": "unreviewed-payload",
                },
                {
                    "role": "activity",
                    "id": _public_id(4),
                    "activityType": "unreviewed-card",
                    "content": {"label": "unreviewed-label"},
                },
            ],
            "messageLinks": [
                {"messageId": user, "uiMessageId": user},
                {"messageId": assistant, "uiMessageId": assistant, "parentMessageId": user},
            ],
            "partialOutput": {
                "text": "unreviewed-partial",
                "tools": [{"name": "unreviewed-tool", "state": "started"}],
                "truncated": True,
            },
            "errorCode": "unreviewed-error",
            "todos": [{"id": "one", "content": "unreviewed-task", "status": "pending"}],
            "display": {
                "messages": [
                    {
                        "id": assistant,
                        "runtime_message_id": assistant,
                        "conversation_id": thread,
                        "role": "assistant",
                        "content": "unreviewed-display-body",
                        "created_at": stamp,
                        "usage": {
                            "prompt_tokens": 19,
                            "completion_tokens": 7,
                            "cache_creation_tokens": 2,
                            "cache_read_tokens": 3,
                            "ttft_ms": 127.5,
                        },
                    }
                ],
                "latest_run": {
                    "id": run,
                    "agent_id": None,
                    "conversation_id": thread,
                    "source": "chat",
                    "status": "failed",
                    "input_preview": "unreviewed-preview",
                    "error_message": "unreviewed-diagnostic",
                    "created_at": stamp,
                    "updated_at": stamp,
                },
            },
        }
    )


async def test_enforced_history_redacts_complete_text_and_limits_sidecars(
    historical_snapshot: AgUiSnapshot,
) -> None:
    protected = await protect_snapshot(
        historical_snapshot, GatePolicy(tenant_id=uuid4(), mode="enforce")
    )

    public = protected.model_dump_json(by_alias=True)
    assert "Recipient address is " in public
    assert "deliver tomorrow" in public
    assert "Delivery confirmed by" in public
    for fragment in ("splitlocal", "example.net", "dispatcher", "example.org", "unreviewed-"):
        assert fragment not in public
    assert [message.id for message in protected.messages] == [
        message.id for message in historical_snapshot.messages[:2]
    ]
    assert protected.thread_id == historical_snapshot.thread_id
    assert protected.message_links == historical_snapshot.message_links
    assert protected.display and historical_snapshot.display
    assert protected.display.messages[0].usage == historical_snapshot.display.messages[0].usage


@pytest.mark.parametrize(
    ("action", "detector", "reason"),
    [
        ("block", "common", GateReason.POLICY_BLOCKED),
        ("redact", "kr_model", GateReason.DETECTOR_UNAVAILABLE),
    ],
)
async def test_historical_plain_text_denial_contains_no_body(
    action: Literal["block", "redact"], detector: Literal["common", "kr_model"], reason: GateReason
) -> None:
    snapshot = AgUiSnapshot.model_validate(
        {
            "threadId": _public_id(0),
            "messages": [
                {"role": "user", "id": _public_id(1), "content": "test-reader@example.org"}
            ],
        }
    )
    policy = GatePolicy(
        tenant_id=uuid4(), mode="enforce", action=action, required_detector=detector
    )
    with pytest.raises(GateRejected) as exc:
        await protect_snapshot(snapshot, policy)

    assert exc.value.reason == reason
    assert "test-reader" not in str(exc.value)


async def test_observation_honors_the_company_egress_minimum() -> None:
    snapshot = AgUiSnapshot.model_validate(
        {
            "threadId": _public_id(0),
            "messages": [
                {"role": "assistant", "id": _public_id(1), "content": "test-reader@example.org"}
            ],
        }
    )
    policy = GatePolicy(
        tenant_id=uuid4(),
        mode="observe",
        minimums=(CompanyMinimum("egress", ("common",), ("EMAIL",), "block"),),
    )
    with pytest.raises(GateRejected) as exc:
        await protect_snapshot(snapshot, policy)

    assert exc.value.reason == GateReason.POLICY_BLOCKED


async def test_free_form_message_id_with_sensitive_digits_is_rejected() -> None:
    snapshot = AgUiSnapshot.model_validate(
        {
            "threadId": _public_id(0),
            "messages": [{"role": "user", "id": "draft-010-1234-5678", "content": "Hello."}],
        }
    )
    with pytest.raises(GateRejected) as exc:
        await protect_snapshot(snapshot, GatePolicy(tenant_id=uuid4(), mode="enforce"))

    assert exc.value.reason == GateReason.POLICY_BLOCKED
    assert "010-1234-5678" not in str(exc.value)


async def test_disabled_policy_preserves_the_history_response(
    historical_snapshot: AgUiSnapshot,
) -> None:
    before = historical_snapshot.model_dump_json(by_alias=True)
    result = await protect_snapshot(historical_snapshot, GatePolicy(tenant_id=uuid4(), mode="off"))
    assert result.model_dump_json(by_alias=True) == before


async def test_transcript_redacts_message_text_and_omits_free_form_sidecars(
    historical_snapshot: AgUiSnapshot,
) -> None:
    from app.agent_runtime.run_secrets import get_run_secrets

    opaque_credential = "opaque-vendor-test-word"
    prior_secrets = get_run_secrets()
    assert historical_snapshot.display
    saved = historical_snapshot.display.messages[0].model_dump()
    transcript = MessagesEnvelope.model_validate(
        {
            "messages": [
                {
                    **saved,
                    "content": "Historical delivery for test-recipient@example.org.",
                    "tool_calls": [{"arguments": {"note": "unreviewed-call"}}],
                    "attachments": [
                        {
                            "id": _public_id(5),
                            "filename": "unreviewed-name.txt",
                            "mime_type": "text/plain",
                            "size_bytes": 12,
                            "url": "/unreviewed-download",
                        }
                    ],
                },
                {**saved, "id": _public_id(6), "role": "tool", "content": "unreviewed-result"},
            ],
            "export_title": f"Shipping update for fake-title@example.net using {opaque_credential}",
            "total_estimated_cost": 0.125,
        }
    )

    protected = await protect_transcript(
        transcript, GatePolicy(tenant_id=uuid4(), mode="enforce"), secret_values={opaque_credential}
    )
    assert get_run_secrets() is prior_secrets

    [message] = protected.messages
    assert message.content.startswith("Historical delivery for ")
    assert message.id == transcript.messages[0].id
    assert message.usage == transcript.messages[0].usage
    assert message.usage and message.usage.ttft_ms == 127.5
    assert protected.total_estimated_cost == 0.125
    assert protected.export_title and protected.export_title.startswith("Shipping update for ")
    assert (
        "fake-title" not in protected.export_title and "example.net" not in protected.export_title
    )
    wire = protected.model_dump_json()
    assert "test-recipient" not in wire
    assert "example.org" not in wire
    assert "unreviewed-" not in wire
    assert opaque_credential not in wire


@pytest.mark.parametrize("status", ["running", "failed"])
async def test_snapshot_and_transcript_withhold_unsealed_turn_fragment(status: str) -> None:
    thread, previous, unfinished = map(_public_id, range(3))
    stamp = datetime.now(UTC)
    saved = [
        {"id": _public_id(index), "role": role, "content": text}
        for index, (role, text) in enumerate(
            (
                ("user", "First request"),
                ("assistant", "Previously completed answer."),
                ("user", "Second request"),
                ("assistant", "Incomplete address private-local-part@"),
            ),
            start=3,
        )
    ]
    run = {
        "id": unfinished,
        "agent_id": None,
        "conversation_id": thread,
        "source": "chat",
        "status": status,
        "created_at": stamp,
        "updated_at": stamp,
    }
    transcript = MessagesEnvelope.model_validate(
        {
            "messages": [{**row, "conversation_id": thread, "created_at": stamp} for row in saved],
            "latest_run": run,
            "active_run": run if status == "running" else None,
        }
    )
    hidden_tool = {
        "id": _public_id(7),
        "role": "tool",
        "toolCallId": "call-one",
        "content": "internal detail",
    }
    checkpoint_messages = [saved[0], hidden_tool, *saved[1:]]
    snapshot = AgUiSnapshot.model_validate(
        {
            "threadId": thread,
            "runId": unfinished,
            "runStatus": status,
            "selectedPhysicalRunId": unfinished,
            "activeRunId": unfinished if status == "running" else None,
            "failedPhysicalRunId": unfinished if status == "failed" else None,
            "activeTipMessageId": saved[-1]["id"],
            "messages": checkpoint_messages,
            "messageLinks": [
                {
                    "messageId": row["id"],
                    "uiMessageId": row["id"],
                    "physicalRunId": previous if index < 3 else unfinished,
                    "parentMessageId": checkpoint_messages[index - 1]["id"] if index else None,
                }
                for index, row in enumerate(checkpoint_messages)
            ],
            "display": transcript,
        }
    )
    policy = GatePolicy(tenant_id=uuid4(), mode="enforce")
    snapshot_view = await protect_snapshot(snapshot, policy, unfinished_run_ids={unfinished})
    transcript_view = await protect_transcript(transcript, policy)
    exported = transcript.model_copy(update={"active_run": None, "latest_run": None})
    exported.withhold_unfinished_output()
    export_view = await protect_transcript(exported, policy)
    assert snapshot_view.active_tip_message_id == saved[2]["id"]
    parents = {link.message_id: link.parent_message_id for link in snapshot_view.message_links}
    assert hidden_tool["id"] not in parents
    assert parents[saved[1]["id"]] == saved[0]["id"]
    for view in (snapshot_view, transcript_view, export_view):
        wire = view.model_dump_json()
        assert "Previously completed answer." in wire
        assert "Second request" in wire
        assert "private-local-part" not in wire


async def test_history_usage_is_bound_to_its_own_authorized_run_and_assistant(
    historical_snapshot: AgUiSnapshot,
) -> None:
    from app.agent_runtime.ag_ui_v1_activities import public_activity_message_id

    data = historical_snapshot.model_dump()
    assistant = historical_snapshot.messages[1].id
    run, physical = "older-turn", _public_id(9)
    activity = public_activity_message_id(run, None, "usage", assistant)
    data["message_links"][1].update(run_id=run, physical_run_id=physical)
    data["message_links"].append(
        {
            "message_id": activity,
            "run_id": run,
            "physical_run_id": physical,
            "parent_message_id": assistant,
        }
    )
    data["messages"].append(
        {
            "role": "activity",
            "id": activity,
            "activity_type": "moldy.usage",
            "content": {
                "assistant_msg_id": assistant,
                "public_message_id": assistant,
                "run_id": run,
                "prompt_tokens": 7,
                "completion_tokens": 3,
                "ttft_ms": 153,
                "unreviewed-extra": "private",
            },
        }
    )
    data["run_id"] = "newer-turn"
    policy = GatePolicy(tenant_id=uuid4(), mode="enforce")
    safe = await protect_snapshot(AgUiSnapshot.model_validate(data), policy)
    card = next(message for message in safe.messages if message.role == "activity")
    assert card.content == {
        "assistant_msg_id": assistant,
        "public_message_id": assistant,
        "run_id": run,
        "prompt_tokens": 7,
        "completion_tokens": 3,
        "ttft_ms": 153,
    }

    data["messages"][-1]["content"]["run_id"] = "newer-turn"
    safe = await protect_snapshot(AgUiSnapshot.model_validate(data), policy)
    assert all(message.role != "activity" for message in safe.messages)


async def test_shared_run_metadata_retains_start_run_metrics_without_free_fields(
    historical_snapshot: AgUiSnapshot,
) -> None:
    from app.conversation_gate.snapshot import protect_run_metadata
    from app.schemas.conversation_run import ConversationRunHistoryResponse

    assert historical_snapshot.display and historical_snapshot.display.latest_run
    record = historical_snapshot.display.latest_run.model_dump()
    record.update(
        source="start",
        metrics={
            "terminal_state": "failed",
            "ttft_ms": 42.0,
            "completion_tokens": 3,
            "usage_complete": True,
            "activity_json": [
                {"kind": "unreviewed-tool", "namespace": ["private"], "name": "private"}
            ],
            "activity_truncated": False,
        },
    )
    safe = protect_run_metadata(ConversationRunHistoryResponse.model_validate(record))
    assert safe and safe.metrics
    assert (safe.metrics.ttft_ms, safe.metrics.completion_tokens) == (42.0, 3)
    assert safe.metrics.activity_json == []
    assert safe.input_preview is None and safe.error_message is None
    assert safe.status == "failed" and safe.source == "start"


async def test_server_id_must_be_bound_to_the_appropriate_field() -> None:
    value = "59843844-1701-4500-99fd-4d8cc3049d64"
    snapshot = AgUiSnapshot(thread_id=_public_id(0), checkpoint_id=value)
    policy = GatePolicy(tenant_id=uuid4(), mode="enforce")
    assert (
        await protect_snapshot(snapshot, policy, verified_checkpoint_ids={value})
    ).checkpoint_id == value
    with pytest.raises(GateRejected) as no_provenance:
        await protect_snapshot(snapshot, policy)
    assert no_provenance.value.reason == GateReason.POLICY_BLOCKED

    with pytest.raises(GateRejected) as client_field:
        await protect_snapshot(
            AgUiSnapshot.model_validate(
                {
                    **snapshot.model_dump(),
                    "messages": [{"role": "user", "id": value, "content": "Hello."}],
                }
            ),
            policy,
            verified_checkpoint_ids={value},
        )
    assert client_field.value.reason == GateReason.POLICY_BLOCKED


async def test_bound_inbox_user_uuid_does_not_exempt_a_public_run_or_model_id() -> None:
    value = "59843844-1701-4500-99fd-4d8cc3049d64"
    stamp = datetime.now(UTC)
    snapshot = {
        "thread_id": _public_id(0),
        "messages": [{"id": value, "role": "user", "content": "Received."}],
        "message_links": [{"message_id": value, "ui_message_id": value}],
        "display": {
            "messages": [
                {
                    "id": value,
                    "runtime_message_id": value,
                    "conversation_id": _public_id(0),
                    "role": "user",
                    "content": "",
                    "created_at": stamp,
                }
            ]
        },
    }
    policy = GatePolicy(tenant_id=uuid4(), mode="enforce")
    safe = await protect_snapshot(
        AgUiSnapshot.model_validate(snapshot), policy, verified_input_ids={value}
    )
    assert (
        safe.messages[0].id == value
        and safe.display
        and safe.display.messages[0].runtime_message_id == value
    )

    for untrusted in (
        {**snapshot, "run_id": value},
        {**snapshot, "messages": [{"id": value, "role": "assistant", "content": "Hello."}]},
    ):
        with pytest.raises(GateRejected) as exc:
            await protect_snapshot(
                AgUiSnapshot.model_validate(untrusted), policy, verified_input_ids={value}
            )
        assert exc.value.reason == GateReason.POLICY_BLOCKED


async def test_scoped_secret_in_a_historical_identity_does_not_escape_on_failure() -> None:
    from app.agent_runtime.run_secrets import get_run_secrets

    opaque_credential = "provider-synthetic-token"
    prior_secrets = get_run_secrets()
    snapshot = AgUiSnapshot(thread_id=_public_id(0), run_id=opaque_credential)
    with pytest.raises(GateRejected):
        await protect_snapshot(
            snapshot,
            GatePolicy(tenant_id=uuid4(), mode="enforce"),
            secret_values={opaque_credential},
        )
    assert get_run_secrets() is prior_secrets


async def test_protected_web_preserves_only_public_quota_recovery(
    historical_snapshot: AgUiSnapshot,
) -> None:
    from langchain_core.messages import AIMessage

    from app.conversation_gate.model_messages import safe_message
    from app.schemas.ag_ui_snapshot import SnapshotQuotaStop

    policy = GatePolicy(tenant_id=uuid4(), mode="enforce", surface="web_chat")
    recovery = {"blocking_reasons": ["week"], "recovery": "policy_change", "retry_at": None}
    marker = {"code": "quota_exceeded", **recovery}
    saved = await safe_message(
        policy,
        AIMessage(content="Stopped", additional_kwargs={"moldy_stop": {**marker, "used": 17}}),
        direction="egress",
    )
    assert saved.additional_kwargs == {"moldy_stop": marker}
    stop = SnapshotQuotaStop.model_validate(marker)
    for link in historical_snapshot.message_links:
        link.quota_stop = stop
    protected = await protect_snapshot(historical_snapshot, policy)
    assert [link.quota_stop for link in protected.message_links] == [None, stop]


async def test_decision_keeps_graph_slot_without_exempting_tool_ids(
    historical_snapshot: AgUiSnapshot,
) -> None:
    from app.schemas.ag_ui_snapshot import AgUiApprovalDecision

    policy = GatePolicy(tenant_id=uuid4(), mode="enforce", surface="web_chat")
    decision = AgUiApprovalDecision(
        message_id=_public_id(3),
        tool_call_id="call_fruit",
        physical_run_id=_public_id(1),
        interrupt_id="262663d89735babbdec0632251285bd1",
        action_index=0,
        decision="approve",
    )
    historical_snapshot.approval_decisions = [decision]
    result = await protect_snapshot(historical_snapshot, policy)
    assert result.approval_decisions == [decision]
    historical_snapshot.approval_decisions = [
        decision.model_copy(update={"tool_call_id": decision.interrupt_id})
    ]
    with pytest.raises(GateRejected):
        await protect_snapshot(historical_snapshot, policy)
