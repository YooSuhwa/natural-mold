"""A snapshot reports only the selected, currently authorized public state."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from ag_ui.core import ActivityMessage, AssistantMessage
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.ag_ui_visibility import ChildVisibility
from app.agent_runtime.message_utils import parse_msg_id
from app.authz.org_context import OrgContext
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.credentials import connection_requirements as requirements
from app.exceptions import ConflictError, NotFoundError
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.tool_connection_wait import ToolConnectionWait
from app.schemas.ag_ui_snapshot import AgUiSnapshot
from app.services import ag_ui_snapshot as api
from app.services.ag_ui_read_cursor import CursorScope
from app.services.ag_ui_read_pending import CurrentReadInterrupts
from app.services.ag_ui_snapshot_history import SnapshotHistory, SnapshotMessageRef
from app.services.ag_ui_snapshot_journal import SnapshotRunReplay
from app.services.ag_ui_snapshot_runs import SnapshotRuns


@dataclass
class Case:
    db: AsyncSession
    conversation: Conversation
    context: OrgContext
    history: SnapshotHistory
    run: ConversationRun
    selection: SnapshotRuns
    replay: SnapshotRunReplay
    resolve: AsyncMock
    pending: AsyncMock

    async def load(
        self,
        *,
        run_id: UUID | None = None,
        public_run_id: str | None = None,
        cursor: str | None = None,
    ) -> AgUiSnapshot:
        return await api.load_ag_ui_snapshot(
            self.db,
            self.conversation,
            self.context,
            run_id=run_id,
            public_run_id=public_run_id,
            cursor=cursor,
        )


@pytest.fixture
def case(monkeypatch: pytest.MonkeyPatch) -> Case:
    cid, rid = uuid4(), uuid4()
    context = OrgContext(uuid4(), uuid4(), uuid4())
    conv = Conversation(id=cid, user_id=context.user_id, message_timestamps={})
    run = ConversationRun(id=rid, conversation_id=cid, status="running", is_active=True)
    entries = (
        SnapshotMessageRef(SystemMessage(content="private model instruction"), 0, "before", None),
        SnapshotMessageRef(
            HumanMessage(id="question", content="question"), 1, "question-cp", "before"
        ),
        SnapshotMessageRef(AIMessage(id="answer", content="saved"), 2, "answer-cp", "question-cp"),
    )
    history = SnapshotHistory(
        "answer-cp",
        entries,
        "checkpoint",
        lineage_checkpoint_ids=("before", "question-cp", "answer-cp"),
        checkpoint_run_ids={"answer-cp": rid},
    )
    runs = SnapshotRuns([run], {"answer": rid}, {rid: "public-r"}, {rid}, False, frozenset({rid}))
    visibility = ChildVisibility(False, frozenset(), frozenset())
    scope = CursorScope(str(cid), "public-r", str(rid), "1", "selected")
    replay = SnapshotRunReplay(
        visibility=visibility,
        scope=scope,
        messages=[{"id": "answer", "role": "assistant", "content": "saved"}],
        cursor="folded-watermark",
        complete=True,
    )
    target = SimpleNamespace(
        run=run,
        scope=scope,
        widget_bindings=frozenset(),
        input_id=None,
        input_status=None,
        revision=None,
        position=None,
    )
    resolve = AsyncMock(return_value=target)
    pending = AsyncMock(return_value=CurrentReadInterrupts())
    monkeypatch.setattr(api, "require_private_conversation", AsyncMock(return_value=conv))
    monkeypatch.setattr(api, "resolve_read_target", resolve)
    monkeypatch.setattr(api, "load_snapshot_history", AsyncMock(return_value=history))
    monkeypatch.setattr(
        api, "collect_conversation_secret_values", AsyncMock(return_value={"CANARY-SUPER-SECRET"})
    )
    monkeypatch.setattr(api, "snapshot_runs", AsyncMock(return_value=runs))
    from app.services.returned_turns import ReturnedTurns

    monkeypatch.setattr(
        "app.services.returned_turns.returned_turns",
        AsyncMock(return_value=ReturnedTurns(set(), set(), set())),
    )
    monkeypatch.setattr(api, "replay_snapshot_run", AsyncMock(return_value=replay))
    monkeypatch.setattr(api, "read_proven_interrupts", pending)
    monkeypatch.setattr(api, "snapshot_waits", AsyncMock(return_value=[]))
    return Case(
        AsyncSession(),
        conv,
        context,
        history,
        run,
        runs,
        replay,
        resolve,
        pending,
    )


@pytest.mark.asyncio
async def test_restored_messages_use_their_own_run_time_only_when_no_recorded_time(
    case: Case,
) -> None:
    case.run.created_at = datetime(2026, 3, 1, 6, 15, tzinfo=UTC)
    view = await case.load()
    assert view.message_links[-1].created_at == case.run.created_at
    assert view.message_links[0].created_at is None
    recorded = datetime(2026, 3, 1, 6, 42, tzinfo=UTC)
    case.conversation.message_timestamps = {
        str(parse_msg_id("answer", case.conversation.id, 2)): recorded.isoformat()
    }
    assert (await case.load()).message_links[-1].created_at == recorded


@pytest.mark.asyncio
async def test_checkpoint_root_has_real_controls_and_new_parser_can_drop_only_active_output(
    case: Case,
) -> None:
    view = await case.load(cursor="foreign-watermark")
    assert [m.id for m in view.messages] == ["question", "answer"]
    assert isinstance(view.messages[-1], AssistantMessage)
    assert view.active_tip_message_id == "answer" and view.cursor == "folded-watermark"
    assert view.active_run_id == "public-r" and view.physical_run_id == str(case.run.id)
    assert view.selected_physical_run_id == str(case.run.id)
    assert view.interrupt_run_id is None
    assert view.message_links[-1].ui_message_id == str(
        parse_msg_id("answer", case.conversation.id, 2)
    )
    assert view.message_links[-1].parent_checkpoint_id == "question-cp"
    assert [
        link.message_id for link in view.message_links if link.run_id != view.active_run_id
    ] == ["question"]
    wire = view.model_dump(mode="json", by_alias=True)
    assert "rawEvent" not in str(wire) and "private model" not in str(wire)
    assert wire["messages"][-1] == {"id": "answer", "role": "assistant", "content": "saved"}
    assert wire["interruptRunId"] is None
    assert wire["approvalDecisions"] == []


@pytest.mark.asyncio
async def test_invalidated_prefix_cannot_echo_an_untrusted_cursor(case: Case) -> None:
    case.replay.complete = False
    view = await case.load(cursor="copied-from-another-run")
    assert view.cursor is None
    assert view.messages[-1].id == "answer"


@pytest.mark.asyncio
async def test_transient_change_to_current_child_or_attachment_rights_invalidates_snapshot(
    case: Case,
) -> None:
    case.resolve.return_value.scope = CursorScope(
        str(case.conversation.id), "public-r", str(case.run.id), "1", "revoked"
    )
    with pytest.raises(ConflictError, match="스냅샷"):
        await case.load()


@pytest.mark.asyncio
async def test_only_confirmed_pending_slots_survive_with_true_owners(case: Case) -> None:
    case.run.status, case.run.is_active = "interrupted", False
    ns = ("tools:child",)
    case.replay.child_namespaces[ns] = "public-child"
    case.replay.pending_namespaces.update({"known": ns})
    case.replay.unresolved_pending_namespaces["revoked"] = None
    case.pending.return_value = SimpleNamespace(
        actionable=True,
        legacy_child_ids=frozenset(),
        legacy_bindings={},
        checkpoint_id="answer-cp",
        expires_at={},
        interrupts=[
            {"id": "known", "value": {"type": "ask_user", "question": "Choose"}, "ns": []},
            {"id": "removed", "value": {"type": "workflow_wait"}, "ns": ["unknown-ns"]},
            {"id": "revoked", "value": {"type": "ask_user", "question": "hidden"}, "ns": []},
            {"id": "root", "value": {"type": "workflow_wait"}, "ns": []},
        ],
    )
    view = await case.load()
    assert view.active_run_id is None and view.physical_run_id is None
    assert view.interrupt_run_id == "public-r" and view.physical_interrupt_run_id == str(
        case.run.id
    )
    assert [(i.id, i.subagent_run_id) for i in view.interrupts] == [
        ("known", "public-child"),
        ("root", None),
    ]
    assert all((i.metadata or {})["moldy"]["actionable"] is False for i in view.interrupts)
    assert all(i.response_schema is None for i in view.interrupts)
    case.pending.return_value.checkpoint_id = "question-cp"
    assert not (await case.load()).interrupts
    case.pending.return_value.checkpoint_id = "later-head"
    with pytest.raises(ConflictError, match="다시 읽어"):
        await case.load()


@pytest.mark.asyncio
async def test_independent_checkpoint_keys_are_scoped_and_f14_metadata_is_typed(case: Case) -> None:
    case.run.status, case.run.is_active = "failed", False
    case.run.error_code = "partial_model_stream"
    case.run.metadata_json = {
        "partial_model_output": {
            "text": "CANARY-SUPER-SECRET",
            "tools": [{"name": "lookup", "state": "unknown"}],
            "truncated": False,
        },
        "private": "provider internals",
    }
    object.__setattr__(case.selection, "independent", True)
    view = await case.load()
    assert [m.id for m in view.messages] == ["answer"]
    assert view.message_links[0].parent_checkpoint_id is None
    assert view.failed_physical_run_id == str(case.run.id) and view.partial_output
    assert view.partial_output.text != "CANARY-SUPER-SECRET"
    assert view.partial_output.tools[0].state == "unknown"
    assert "provider internals" not in view.model_dump_json()
    case.run.error_code = "never_publish_this_value"
    new_view = await case.load()
    assert new_view.error_code == "run_failed" and new_view.partial_output is None


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["recovery_steer_unconfirmed", "recovery_model_attempt_limit"])
async def test_snapshot_keeps_the_reason_a_failed_input_cannot_be_retried(
    case: Case, code: str
) -> None:
    case.run.status = "failed"
    case.run.is_active = False
    case.run.error_code = code
    case.run.error_message = "private provider diagnostic"
    view = await case.load()
    assert view.error_code == code and view.partial_output is None
    assert "private provider diagnostic" not in view.model_dump_json()


@pytest.mark.asyncio
async def test_requested_sibling_refused_and_queue_not_active(case: Case) -> None:
    with pytest.raises(NotFoundError):
        await case.load(run_id=uuid4())
    target = SimpleNamespace(
        run=None, input_id=None, input_status="pending", revision=1, position=2, scope=None
    )
    case.resolve.side_effect = [target, case.resolve.return_value, target]
    queued = await case.load(public_run_id="queue-receipt")
    assert queued.run_id == "queue-receipt" and queued.position == 2
    assert queued.selected_physical_run_id is None
    assert queued.active_run_id is None and queued.physical_run_id is None and queued.cursor is None


@pytest.mark.asyncio
async def test_live_legacy_child_requires_shared_post_authority(case: Case) -> None:
    case.run.status, case.run.is_active = "interrupted", False
    ns = ("tools:legacy",)
    case.replay.child_namespaces[ns] = "child"
    case.replay.subagents.append(
        {
            "subagentRunId": "child",
            "parentMessageId": "answer",
            "name": "research",
            "status": "running",
        }
    )
    case.pending.return_value = SimpleNamespace(
        actionable=True,
        legacy_child_ids=frozenset(),
        legacy_bindings={},
        checkpoint_id="answer-cp",
        expires_at={},
        interrupts=[
            {"id": "live", "ns": list(ns), "value": {"type": "ask_user", "question": "Choose"}}
        ],
    )
    case.pending.return_value.legacy_child_ids = frozenset({"live"})
    view = await case.load()
    assert view.subagents[0].legacy_interrupt_access
    assert view.subagents[0].status == "interrupted" and view.subagents[0].interrupt_ids == ["live"]
    assert (view.interrupts[0].metadata or {})["moldy"]["legacyInterruptAccess"] is True
    case.pending.return_value.actionable = False
    case.pending.return_value.legacy_child_ids = frozenset()
    denied = await case.load()
    assert not denied.subagents[0].legacy_interrupt_access
    assert (denied.interrupts[0].metadata or {})["moldy"]["actionable"] is False
    assert denied.interrupts[0].response_schema is None


@pytest.mark.asyncio
async def test_snapshot_refuses_a_legacy_grant_revoked_before_delivery(case: Case) -> None:
    case.run.status, case.run.is_active = "interrupted", False
    first = CurrentReadInterrupts(checkpoint_id="answer-cp", actionable=True)
    revoked = CurrentReadInterrupts(checkpoint_id="answer-cp", actionable=False)
    case.pending.side_effect = [first, revoked]
    with pytest.raises(ConflictError):
        await case.load()


@pytest.mark.asyncio
async def test_past_child_outcomes_do_not_reintroduce_interrupt_identifiers(case: Case) -> None:
    case.run.status, case.run.is_active = "completed", False
    case.replay.subagents.append(
        {
            "subagentRunId": "old-child",
            "name": "research",
            "status": "interrupted",
            "interruptIds": ["stale-approval"],
            "parentMessageId": "answer",
        }
    )
    view = await case.load()
    assert view.subagents[0].interrupt_ids == []
    assert not view.subagents[0].legacy_interrupt_access
    assert "stale-approval" not in view.model_dump_json()


@pytest.mark.asyncio
async def test_explicit_historical_receipt_keeps_its_own_physical_identity(
    case: Case,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case.run.status, case.run.is_active = "completed", False
    later = ConversationRun(
        id=uuid4(), conversation_id=case.conversation.id, status="running", is_active=True
    )
    later_scope = CursorScope(
        str(case.conversation.id), "public-later", str(later.id), "1", "selected"
    )
    case.selection.candidates.append(later)
    case.selection.public_ids[later.id] = "public-later"
    case.selection.branch_verified.add(later.id)
    later_replay = SnapshotRunReplay(visibility=case.replay.visibility, scope=later_scope)
    replay = AsyncMock(side_effect=[case.replay, later_replay])
    monkeypatch.setattr(api, "replay_snapshot_run", replay)
    first = case.resolve.return_value
    last = SimpleNamespace(run=later, scope=later_scope, input_id=None, widget_bindings=frozenset())
    case.resolve.side_effect = [first, first, last]
    view = await case.load(public_run_id="public-r")
    assert (view.run_id, view.run_status, view.selected_physical_run_id) == (
        "public-r",
        "completed",
        str(case.run.id),
    )
    assert (view.active_run_id, view.physical_run_id, view.latest_physical_run_id) == (
        "public-later",
        str(later.id),
        str(later.id),
    )


@pytest.mark.asyncio
async def test_checkpoint_widget_uses_final_physical_binding_and_public_issuer(
    case: Case,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    call, binding = "raw-weather-call", str(uuid4())
    physical = str(case.run.id)
    issuer = AIMessage(
        id="weather-question",
        content="",
        tool_calls=[{"name": "show_weather", "id": call, "args": {}}],
    )
    result = ToolMessage(
        id="weather-result",
        name="show_weather",
        tool_call_id=call,
        content="Weather",
        artifact={
            "mcp_app": {
                "version": 1,
                "binding_id": binding,
                "run_id": physical,
                "resource_uri": "ui://private/weather",
                "tool_meta": {},
            },
            "structured_content": {"privateData": "private weather payload"},
        },
    )
    history = SnapshotHistory(
        "result-cp",
        (
            SnapshotMessageRef(issuer, 0, "issuer-cp", None),
            SnapshotMessageRef(result, 1, "result-cp", "issuer-cp"),
        ),
        "checkpoint",
        ("issuer-cp", "result-cp"),
        checkpoint_run_ids={"issuer-cp": case.run.id, "result-cp": case.run.id},
    )
    monkeypatch.setattr(api, "load_snapshot_history", AsyncMock(return_value=history))
    case.selection.message_runs.update(
        {"weather-question": case.run.id, "weather-result": case.run.id}
    )
    case.replay.messages = []
    case.replay.complete = False
    case.resolve.return_value.widget_bindings = frozenset({(call, binding)})

    view = await case.load()
    cards = [m for m in view.messages if isinstance(m, ActivityMessage)]
    assert len(cards) == 1
    card = cards[0]
    author = next(m for m in view.messages if isinstance(m, AssistantMessage))
    assert author.tool_calls
    public_call = author.tool_calls[0].id
    assert call != public_call
    assert card.activity_type == "moldy.mcp_app"
    assert card.content["run_id"] == physical and card.content["binding_id"] == binding
    assert (card.content["tool_call_id"], card.content["public_tool_call_id"]) == (
        call,
        public_call,
    )
    pointer = next(link for link in view.message_links if link.message_id == card.id)
    assert (pointer.parent_message_id, pointer.parent_tool_call_id) == (author.id, public_call)
    assert (
        "private weather payload" not in view.model_dump_json()
        and "ui://private" not in view.model_dump_json()
    )

    case.resolve.return_value.widget_bindings = frozenset()
    withdrawn = await case.load()
    assert not any(isinstance(m, ActivityMessage) for m in withdrawn.messages)
    assert binding not in withdrawn.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", [*GateReason, "provider-private-reason"])
async def test_failed_snapshot_exposes_only_known_gate_reasons(case: Case, reason: str) -> None:
    case.run.status = "failed"
    case.run.is_active = False
    case.run.error_code = reason
    view = await case.load()
    assert view.error_code == (reason if reason in GateReason else "run_failed")


@pytest.mark.asyncio
async def test_run_read_authority_is_rechecked_after_output_inspection(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = GatePolicy(case.context.tenant_id, "enforce")
    monkeypatch.setattr(api, "conversation_output_policy", AsyncMock(return_value=policy))
    inspect = api.protect_snapshot

    async def inspect_then_revoke(
        snapshot: AgUiSnapshot, policy: GatePolicy, **kwargs: Any
    ) -> AgUiSnapshot:
        checked = await inspect(snapshot, policy, **kwargs)
        case.resolve.side_effect = NotFoundError("resume_not_found", "Run not found")
        return checked

    monkeypatch.setattr(api, "protect_snapshot", inspect_then_revoke)
    with pytest.raises(NotFoundError, match="Run not found"):
        await case.load()


@pytest.mark.asyncio
async def test_old_generated_user_id_requires_the_receipt_of_its_checkpoint_run(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked = GatePolicy(case.context.tenant_id, "enforce")
    monkeypatch.setattr(api, "conversation_output_policy", AsyncMock(return_value=checked))
    legacy_id = UUID("6fd95fcf-c624-585f-aa52-acef6db709f4")
    system, question, answer = case.history.messages
    root = replace(question, message=HumanMessage(id=str(legacy_id), content="historical question"))
    history = replace(case.history, messages=(system, root, answer))
    monkeypatch.setattr(api, "load_snapshot_history", AsyncMock(return_value=history))
    case.selection.message_runs[str(legacy_id)] = case.run.id
    case.replay.input_id = legacy_id
    case.resolve.return_value.input_id = legacy_id
    view = await case.load()
    assert view.messages[0].id == str(legacy_id)

    del case.selection.message_runs[str(legacy_id)]
    with pytest.raises(GateRejected) as rejected:
        await case.load()
    assert rejected.value.reason == GateReason.POLICY_BLOCKED


@pytest.mark.asyncio
async def test_checkpoint_quota_stop_only_projects_recovery_on_assistant_link(case: Case) -> None:
    marker = {
        "code": "quota_exceeded",
        "kind": "weekly_spend",
        "blocking_reasons": ["week", "month"],
        "recovery": "reset",
        "retry_at": "2027-01-01T00:00:00Z",
        "limit": "CANARY-SUPER-SECRET",
    }
    for ref in case.history.messages:
        if isinstance(ref.message, (HumanMessage, AIMessage)):
            ref.message.additional_kwargs["moldy_stop"] = marker
    view = await case.load()
    links = view.model_dump(mode="json", by_alias=True)["messageLinks"]
    assert "quotaStop" not in links[0]
    assert links[-1]["messageId"] == view.active_tip_message_id
    assert links[-1]["quotaStop"] == {
        "blocking_reasons": ["week", "month"],
        "recovery": "reset",
        "retry_at": "2027-01-01T00:00:00Z",
    }


def _kept_requirement(context: OrgContext, *, required: bool) -> dict[str, Any]:
    return requirements.requirement(
        reason="expired",
        resource_type="mcp_server",
        resource_id=uuid4(),
        resource_name="Confluence",
        subject_user_id=context.user_id,
        requester_user_id=context.user_id,
        connect_kind="oauth",
        required=required,
        tool_names=["search"],
        credential_id=uuid4(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [True, False])
async def test_left_out_tools_kept_while_the_card_was_on_show_only_with_the_card_flag(
    case: Case, monkeypatch: pytest.MonkeyPatch, card: bool
) -> None:
    """A run kept the optional tools it left out while the card flag was on (1-1). With
    the flag turned off the answer shows as it did before the card (off is today's
    behaviour), so the snapshot sends no ``connectionSkipped``."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", card)
    monkeypatch.setattr(api, "config_viewable_for", AsyncMock(return_value=False))
    case.run.status, case.run.is_active = "completed", False
    case.run.metadata_json = {
        requirements.SKIPPED_KEY: [_kept_requirement(case.context, required=False)]
    }
    view = await case.load()
    [answer] = [link for link in view.message_links if link.message_id == "answer"]
    assert bool(answer.connection_skipped) is card
    links = view.model_dump(mode="json", by_alias=True)["messageLinks"]
    assert any("connectionSkipped" in link for link in links) is card


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [True, False])
async def test_a_failed_runs_kept_connection_shows_only_with_the_card_flag(
    case: Case, monkeypatch: pytest.MonkeyPatch, card: bool
) -> None:
    """A run failed with its connection kept while the card flag was on (1-2, 1-5). With
    the flag turned off the failure shows as the plain error, without ``connection``."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", card)
    monkeypatch.setattr(api, "config_viewable_for", AsyncMock(return_value=False))
    case.run.status, case.run.is_active = "failed", False
    case.run.error_code = "credential_binding_required"
    case.run.metadata_json = {
        requirements.CONNECTION_KEY: [_kept_requirement(case.context, required=True)]
    }
    view = await case.load()
    assert view.failed_physical_run_id == str(case.run.id)
    assert (view.connection is not None) is card
    assert ("connection" in view.model_dump(mode="json", by_alias=True)) is card


def _retry_wait(case: Case, status: str, *, run_id: UUID | None = None) -> ToolConnectionWait:
    return ToolConnectionWait(
        id=uuid4(),
        conversation_id=case.conversation.id,
        user_id=case.context.user_id,
        target_kind="retry",
        source_run_id=run_id or case.run.id,
        status=status,
        requirements=[],
        check_seq=0,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("statuses", "other_run", "shown"),
    [
        (["waiting"], False, True),
        (["verifying"], False, True),
        (["continuing"], False, True),
        (["released"], False, True),
        (["canceled"], False, False),
        (["expired"], False, False),
        (["superseded"], False, False),
        (["waiting", "canceled"], False, True),
        (["released", "expired"], False, False),
        (["waiting"], True, False),
    ],
)
async def test_a_failed_runs_retry_wait_keeps_its_card_with_the_card_flag_off(
    case: Case,
    monkeypatch: pytest.MonkeyPatch,
    statuses: list[str],
    other_run: bool,
    shown: bool,
) -> None:
    """With the card flag off a wait is still handled to the end and the snapshot still
    sends it (rollout, 2-7), and a retry wait shows only in the failed bubble's card, which
    the client draws from ``connection`` (2-3). So the failed run keeps its connection while
    the retry wait the client shows for it (the active one, else the latest) is active or
    released, and shows the plain error once that wait is over or belongs to another run."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    monkeypatch.setattr(api, "config_viewable_for", AsyncMock(return_value=False))
    case.run.status, case.run.is_active = "failed", False
    case.run.error_code = "credential_binding_required"
    case.run.metadata_json = {
        requirements.CONNECTION_KEY: [_kept_requirement(case.context, required=True)]
    }
    run_id = uuid4() if other_run else None
    waits = [_retry_wait(case, status, run_id=run_id) for status in statuses]
    monkeypatch.setattr(api, "snapshot_waits", AsyncMock(return_value=waits))
    view = await case.load()
    assert [wait.status for wait in view.connection_waits] == statuses
    assert view.failed_physical_run_id == str(case.run.id)
    assert (view.connection is not None) is shown


@pytest.mark.asyncio
async def test_current_run_does_not_restart_an_older_unfinished_plan(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    previous = uuid4()
    plan = ({"id": "draft", "content": "Earlier document", "status": "in_progress"},)
    history = replace(case.history, todos=plan, checkpoint_run_ids={"answer-cp": previous})
    monkeypatch.setattr(api, "load_snapshot_history", AsyncMock(return_value=history))
    assert not (await case.load()).todos
    history.checkpoint_run_ids["answer-cp"] = case.run.id
    assert [todo.content for todo in (await case.load()).todos] == ["Earlier document"]
    history.checkpoint_run_ids["answer-cp"] = previous
    case.selection.public_ids[previous] = "public-r"
    assert [todo.content for todo in (await case.load()).todos] == ["Earlier document"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "code", "marked"),
    [
        ("failed", "recovery_effect_unconfirmed", True),
        ("failed", "provider_timeout", False),
        ("completed", "recovery_effect_unconfirmed", False),
    ],
)
async def test_only_unconfirmed_assistant_links_carry_a_recovery_warning(
    case: Case, status: str, code: str, marked: bool
) -> None:
    case.run.status, case.run.is_active, case.run.error_code = status, False, code
    view = await case.load()
    question, answer = view.model_dump(mode="json", by_alias=True)["messageLinks"]
    assert "unconfirmedEffect" not in question
    if marked:
        assert answer["unconfirmedEffect"] is True
    else:
        assert "unconfirmedEffect" not in answer


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["moldy_input_limit_missing", "moldy_input_limit_exceeded"])
async def test_snapshot_restores_local_limit_reason_without_diagnostics(
    case: Case, code: str
) -> None:
    case.run.status = "failed"
    case.run.is_active = False
    case.run.error_code = code
    case.run.error_message = "private model configuration"
    view = await case.load()
    assert view.error_code == code and view.failed_physical_run_id == str(case.run.id)
    assert "private model configuration" not in view.model_dump_json()
