import json
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from langchain.agents.middleware import ModelRequest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool
from sqlalchemy import func, select

from app.agent_runtime import moldy_draft_tool
from app.agent_runtime.moldy_refused_calls import NO_DRAFT, RESULT_TURN
from app.agent_runtime.prepared_run_tool_inputs import append_main_tools
from app.agent_runtime.recovery_tool_middleware import RecoveryToolMiddleware
from app.approvals import service
from app.approvals.moldy_access import DRAFT, DRAFT_REF, DRAFT_RISK
from app.approvals.tool_modes import ToolApprovalPlan
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.guardrails.tool_risk import ToolRiskPolicy
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.models.moldy_access import AccessSession, PrivateDraft
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from app.tools.keys import ref_of
from app.tools.risk import get_tool_risk, interrupt_policy_for_tool
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_chat_recovery_tool_receipts import request
from tests.test_moldy_access import accounts as accounts
from tests.test_moldy_access import apply, command, company_mode, fresh, prepare
from tests.test_moldy_access import ready as ready
from tests.test_moldy_access_policy import RELAXED
from tests.test_moldy_access_run import CTX
from tests.test_moldy_access_run import queue as queue
from tests.test_moldy_access_runtime import synthetic
from tests.test_moldy_sessions import configured as configured
from tests.test_tool_result_boundary import marked

pytestmark = pytest.mark.usefixtures("concurrent_sqlite_sessions")
TEXT = "동네 책방에서 다음 주 수요일에 만나요."


async def start(db, client, queue, ready, *, full=True):
    if full:
        await apply(client, await prepare(client, ready))
    await queue(await fresh(client))
    cid = UUID(ready["execution_conversation_id"])
    claimed = await claim_next_input(db, conversation_id=cid, context=CTX)
    assert claimed
    run = claimed.run
    await transition_run(db, run, "running", worker_instance_id="draft-worker")
    fence = claim_run_owner(run, "draft-worker")
    await db.commit()
    assert fence.main_draft == ("full" if full else "standard")
    return run, fence


async def invoke(fence, text=TEXT):
    tool = moldy_draft_tool.tool()
    req = request(tool, text=text)

    async def send(item):
        return await tool.ainvoke(item.tool_call)

    with run_fence_scope(fence):
        result = await RecoveryToolMiddleware().awrap_tool_call(req, send)
    assert isinstance(result, ToolMessage) and isinstance(result.content, str)
    return json.loads(result.content)


async def resume(db, run, *, decision="approve"):
    await transition_run(db, run, "interrupted", interrupt_id="review")
    pending = service.PendingInterrupt(
        "review",
        {
            "action_requests": [{"name": DRAFT, "args": {"text": TEXT}}],
            "review_configs": [{"action_name": DRAFT, "allowed_decisions": ["approve", "reject"]}],
        },
    )
    rows = await service.record_pending(db, run, [pending], origin=service.RunOrigin())
    assert len(rows) == 1
    await db.commit()
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=run.conversation_id,
            root_agent_id=run.agent_id,
            context=CTX,
            source="chat",
            run_source="resume",
            parent_run_id=run.id,
            interrupt_id="review",
            input_preview=None,
        ),
    )
    claimed = await service.claim(
        db,
        service.Claim(
            run.id, {"review": [decision]}, "chat", CTX.user_id, resumed_run_id=accepted.run_id
        ),
    )
    assert len(claimed) == 1
    continued = await db.get_one(ConversationRun, accepted.run_id)
    await transition_run(db, continued, "running", worker_instance_id="approval-worker")
    fence = claim_run_owner(continued, "approval-worker")
    await db.commit()
    assert fence.main_draft == "standard"
    return fence


async def test_only_one_reviewed_draft_tool_and_policy_exemption(db, client, queue, ready):
    _, fence = await start(db, client, queue, ready)
    tools = []
    append_main_tools(tools, AsyncMock(), True, RELAXED, main_draft=True)
    (draft,) = [t for t in tools if t.name == DRAFT]
    assert ref_of(draft) == DRAFT_REF and get_tool_risk(draft).risk_level == DRAFT_RISK
    assert not get_tool_risk(draft).trigger_safe
    assert type(draft) is moldy_draft_tool.DraftTool
    policy = {**interrupt_policy_for_tool(draft), "edit_file": True}
    assert policy[DRAFT] and "edit" not in policy[DRAFT]["allowed_decisions"]

    def plan(
        tool: BaseTool = draft,
        guard: bool = False,
        company: ToolRiskPolicy | None = RELAXED,
        legacy: frozenset[str] = frozenset(),
    ):
        return moldy_draft_tool.apply_access(
            [tool],
            policy,
            ToolApprovalPlan("chat", company=company, legacy_always=legacy),
            company,
            guard_approval=guard,
        )

    assert plan() == policy
    with run_fence_scope(fence):
        assert plan() == {"edit_file": True}
        assert plan(guard=True) == plan(company=None) == plan(synthetic(DRAFT)) == policy
        assert plan(legacy=frozenset({DRAFT})) == policy
        assert not json.loads(await draft.ainvoke({"text": TEXT}))["saved"]
    with run_fence_scope(replace(fence, main_draft="standard")):
        assert plan() == policy


async def test_confirmed_direct_copy_uses_dispatch_receipt_and_private_storage(
    db, client, queue, ready
):
    run, fence = await start(db, client, queue, ready)
    response = await invoke(fence)
    assert response["saved"], response
    draft = (await db.scalars(select(PrivateDraft))).one()
    assert response["draft_id"] == str(draft.id) and TEXT not in draft.encrypted
    assert run.metadata_json and str(draft.command_id) == run.metadata_json["queue_input_id"]
    receipt = (await db.scalars(select(ConversationRunToolReceipt))).one()
    assert receipt.status == "completed" and receipt.result_json is None
    assert (await client.get("/api/moldy/drafts/" + str(draft.id))).json()["text"] == TEXT


async def test_private_copy_receipt_survives_the_web_gate(db, client, queue, ready, monkeypatch):
    from app.conversation_gate import runtime_ids
    from app.conversation_gate.ingress import inspect_text
    from tests.test_conversation_gate_model import POLICY

    _, fence = await start(db, client, queue, ready)
    policy = replace(POLICY, surface="web_chat", tenant_id=CTX.tenant_id)
    ambiguous = UUID("b97cd123-456e-4a8b-bcaa-22cad5ae00fd")
    stable = UUID("baacdeef-aaaa-4aaa-8bcc-cccccccccccc")
    assert await inspect_text(policy, str(ambiguous), direction="egress") != str(ambiguous)
    candidates = iter((ambiguous, stable))
    monkeypatch.setattr(runtime_ids, "uuid4", lambda: next(candidates))
    receipt = await invoke(fence)
    assert receipt == {"saved": True, "draft_id": str(stable)}
    assert await db.scalar(select(PrivateDraft.id)) == stable
    content = json.dumps(receipt)
    assert await inspect_text(policy, content, direction="egress") == content


@pytest.mark.parametrize(
    "key", ["id", "command_id", "preference_id", "user_id", "org_id", "tenant_id"]
)
async def test_private_copy_cannot_move_to_a_different_address(db, client, queue, ready, key):
    from app.security.moldy_draft_text import open_copy

    _, fence = await start(db, client, queue, ready)
    assert (await invoke(fence))["saved"]
    stored = (await db.scalars(select(PrivateDraft))).one()
    assert open_copy(stored) == TEXT
    fields = ("id", "command_id", "preference_id", "user_id", "org_id", "tenant_id")
    address = {field: getattr(stored, field) for field in fields}
    address[key] = uuid4()
    with pytest.raises(ValueError, match="Unavailable private copy"):
        open_copy(PrivateDraft(**address, encrypted=stored.encrypted))


@pytest.mark.parametrize("mode", ["legacy", "revoke", "expire", "read_only", "company", "logout"])
async def test_recheck_at_effect_boundary(db, client, queue, ready, accounts, mode):
    _, fence = await start(db, client, queue, ready, full=mode != "legacy")
    if mode == "revoke":
        await apply(client, command(await fresh(client), "standard"))
    elif mode == "expire":
        from app.services import moldy_access_state

        row = (await db.scalars(select(AccessSession))).one()
        assert row.confirmed_at
        from unittest.mock import patch

        with patch.object(
            moldy_access_state, "now", return_value=row.expires_at.replace(tzinfo=UTC)
        ):
            assert not (await invoke(fence))["saved"]
        assert await db.scalar(select(PrivateDraft.id)) is None
        return
    elif mode == "read_only":
        await apply(client, command(await fresh(client)))
    elif mode == "company":
        await company_mode(db, "approval")
    elif mode == "logout":
        from app.models.login_session import LoginSession

        login = await db.get_one(LoginSession, accounts[0])
        login.revoked_at = datetime.now(UTC)
        await db.commit()
    assert not (await invoke(fence)).get("saved")
    assert not await db.scalar(select(PrivateDraft.id))


@pytest.mark.parametrize(
    ("field", "revision"),
    [("DRAFT_DESTINATION", "another-workspace"), ("DRAFT_VERSION", "private-text-next")],
)
async def test_copy_destination_and_tool_revision_remain_pinned_until_effect(
    db, client, queue, ready, monkeypatch, field, revision
):
    from app.services import moldy_access_state

    _, fence = await start(db, client, queue, ready)
    active = await fresh(client)
    assert active["access"]["effective"] == "full"
    monkeypatch.setattr(moldy_access_state, field, revision)
    changed = await fresh(client)
    assert changed["access"]["revision"] != active["access"]["revision"]
    assert changed["access"]["effective"] == "standard"
    assert changed["access"]["reason"] == "revoked"
    assert not (await invoke(fence)).get("saved")
    assert await db.scalar(select(PrivateDraft.id)) is None


@pytest.mark.parametrize("scenario", ["approve", "reject", "changed", "downgrade"])
async def test_standard_requires_exact_verified_approval(db, client, queue, ready, scenario):
    run, _ = await start(db, client, queue, ready, full=False)
    fence = await resume(db, run, decision="reject" if scenario == "reject" else "approve")
    if scenario == "downgrade":
        await apply(client, command(await fresh(client)))
    response = await invoke(fence, TEXT if scenario != "changed" else f"{TEXT} 변경")
    assert bool(response.get("saved")) == (scenario == "approve"), response
    assert await db.scalar(select(func.count()).select_from(PrivateDraft)) == int(
        scenario == "approve"
    )


@pytest.mark.parametrize("full", [False, True])
async def test_graph_applies_access_before_human_approval(
    db, client, queue, ready, full, monkeypatch
):
    from langchain_core.messages import AIMessage, HumanMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from app.agent_runtime.moldy_platform import main_tools_scope
    from app.config import settings
    from app.conversation_gate.policy import current_web_ingress_policy
    from app.schemas.conversation_gate import ConversationGateConfig
    from app.services.ag_ui_start_input import start_message_id
    from app.services.moldy_platform import read
    from tests.test_conversation_gate_model import _build_agent, _config, _RecordingModel
    from tests.test_conversation_gate_web_input_shapes import _publish_policy
    from tests.test_moldy_access_run import send

    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))
    policy = await current_web_ingress_policy(db, CTX.tenant_id)
    assert policy.mode == "enforce"
    ready = await fresh(client)
    run, fence = await start(db, client, queue, ready, full=full)
    assert run.metadata_json
    _, body = send(ready)
    message = HumanMessage(
        id=run.metadata_json["queue_input_id"], content="작업함에 사본을 저장해 줘"
    )
    assert message.id == start_message_id(
        run.conversation_id, body["runId"], body["messages"][-1]["id"], protected=True
    )
    tools = []
    append_main_tools(tools, read, True, RELAXED, main_draft=True)
    (draft,) = [t for t in tools if t.name == DRAFT]
    model = _RecordingModel(
        profile={"max_input_tokens": 128000},
        responses=[
            AIMessage(
                content="", tool_calls=[{"name": DRAFT, "id": "copy", "args": {"text": TEXT}}]
            ),
            AIMessage(content="완료"),
        ],
    )
    with run_fence_scope(fence), main_tools_scope(fence, read):
        graph = _build_agent(
            model,
            tools,
            "도와주세요.",
            conversation_gate=policy,
            checkpointer=InMemorySaver(),
            interrupt_on=interrupt_policy_for_tool(draft),
            tool_risk=RELAXED,
        )
        output = await graph.ainvoke({"messages": [message]}, _config())
    if full:
        assert not output.get("__interrupt__")
        assert len(model.seen) == 2
        saved_id = await db.scalar(select(PrivateDraft.id))
        assert saved_id and str(saved_id) not in repr(model.seen)
        saved = model.seen[-1][-1]
        assert isinstance(saved, ToolMessage)
        assert saved.content == marked('{"saved":true}', saved.tool_call_id)
        assert output["messages"][-1].content == "완료"
    else:
        [pending] = output["__interrupt__"]
        assert pending.value["action_requests"][0]["name"] == DRAFT
        assert len(model.seen) == 1
        assert not await db.scalar(select(PrivateDraft.id))


async def test_expiry_during_private_inspection_rolls_back_effect(
    db, client, queue, ready, monkeypatch
):
    from app.chat_recovery import moldy_draft_execution
    from app.services import moldy_access_state

    _, fence = await start(db, client, queue, ready)
    active = (await db.scalars(select(AccessSession))).one()
    expired = active.expires_at.replace(tzinfo=UTC)
    store = moldy_draft_execution.store_locked

    async def cross_expiry(*args):
        result = await store(*args)
        monkeypatch.setattr(moldy_access_state, "now", lambda: expired)
        return result

    monkeypatch.setattr(moldy_draft_execution, "store_locked", cross_expiry)
    assert not (await invoke(fence))["saved"]
    assert not await db.scalar(select(PrivateDraft.id))


async def test_access_logs_exclude_text_identity_and_grant(
    db, client, queue, ready, accounts, caplog
):
    import logging

    caplog.set_level(logging.INFO, logger="app.approvals.moldy_access")
    _, fence = await start(db, client, queue, ready)
    assert (await invoke(fence))["saved"]
    events = [
        record.getMessage()
        for record in caplog.records
        if record.name == "app.approvals.moldy_access"
    ]
    assert events == [
        "moldy_access event=preview mode=full",
        "moldy_access event=changed mode=full",
        "moldy_access event=saved mode=full",
    ]
    for value in (TEXT, str(accounts[0]), str(fence.run_id), str(CTX.user_id)):
        assert all(value not in event for event in events)


def answered(content: str) -> ModelRequest:
    call = {"name": DRAFT, "id": "call", "args": {"text": TEXT}}
    return ModelRequest(
        model=FakeListChatModel(responses=[]),
        messages=[
            HumanMessage("저장해 주세요"),
            AIMessage("", tool_calls=[call]),
            ToolMessage(content, name=DRAFT, tool_call_id="call", status="error"),
        ],
    )


@pytest.mark.parametrize("content", [NO_DRAFT, RESULT_TURN, '{"unavailable":true}'])
async def test_the_model_writes_on_after_a_turn_that_cannot_save(content):
    asked = answered(content)
    assert moldy_draft_tool.for_model(asked) is asked


@pytest.mark.parametrize(
    ("content", "said"),
    [
        ('{"saved":false,"code":"ACCESS_CHANGED"}', "현재 권한으로는 저장이 제한되어"),
        ('{"code":"ACCESS_READ_ONLY","executed":false}', "현재 권한으로는 저장이 제한되어"),
        ("저장하지 못했습니다", "저장 여부를 확인하지 못했어요."),
    ],
)
async def test_a_denied_or_unknown_save_still_ends_with_a_fixed_sentence(content, said):
    answer = moldy_draft_tool.for_model(answered(content))
    assert isinstance(answer, AIMessage) and answer.text.startswith(said)
