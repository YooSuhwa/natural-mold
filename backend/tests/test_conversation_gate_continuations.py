from dataclasses import replace
from typing import Any, Literal
from uuid import UUID, uuid4

import pytest
from ag_ui.core import RunAgentInput
from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import (
    LOCAL_DETECTOR_VERSION,
    GatePolicy,
    current_web_ingress_policy,
)
from app.conversation_runs.jobs import protected_job_type
from app.conversation_runs.site import PREVIOUS_GATED_RUN_JOB, RUN_JOB
from app.dependencies import CurrentUser
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.jobs.worker import Worker
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.approval_request import ApprovalRequest
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.schemas.conversation_resume import InputRespondParams
from app.services.ag_ui_commands import bind_command, find_or_reserve
from app.services.ag_ui_fork_checkpoints import load_fork_checkpoint
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.ag_ui_submission import submit_ag_ui_run
from app.services.conversation_resume_execution import resume_conversation
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.execution_gateway_testkit import seed_graph
from tests.conftest import TestSession
from tests.test_ag_ui_fork_checkpoints import conversation_graph
from tests.test_ag_ui_resume import FIRST, _approval, _pending, _resolved, _slot


@pytest.mark.parametrize("implicit", [False, True])
@pytest.mark.parametrize("operation", ["edit", "regenerate"])
@pytest.mark.usefixtures("automatic_web_protection")
async def test_published_policy_rejects_missing_head_but_recovers_committed_binding(
    db: AsyncSession,
    operation: str,
    implicit: bool,
) -> None:
    seed = await seed_graph(db, conversations=1)
    ctx, cid = seed.context, seed.conversation_ids[0]
    user = CurrentUser(id=ctx.user_id, name="User", email="user@example.test")
    request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})
    conv = await db.get(Conversation, cid)
    tenant = await db.get(Tenant, ctx.tenant_id)
    assert conv and tenant
    body = RunAgentInput.model_validate(
        {
            "threadId": str(cid),
            "runId": "prior",
            "tools": [],
            "context": [],
            "state": {},
            "messages": [{"role": "user", "id": "u", "content": "alice@example.test"}]
            if operation == "edit"
            else [],
            "forwardedProps": {"moldy": {"operation": operation, "checkpointId": str(uuid4())}},
        }
    )
    admission = await find_or_reserve(db, ctx, cid, body.run_id, ag_ui_request_digest(body))
    prior = ConversationRun(
        tenant_id=ctx.tenant_id,
        org_id=ctx.org_id,
        conversation_id=cid,
        user_id=ctx.user_id,
        agent_id=seed.agent_id,
        source=operation,
        status="completed",
    )
    db.add(prior)
    await db.flush()
    bound = await bind_command(db, admission, run_id=prior.id)
    if implicit:
        assert SETTINGS_KEY not in tenant.settings and WEB_PUBLISHED_KEY not in tenant.settings
    else:
        tenant.settings = {
            **(tenant.settings or {}),
            SETTINGS_KEY: ConversationGateConfig(
                web_mode="enforce", prohibit_original=True
            ).model_dump(),
            WEB_PUBLISHED_KEY: True,
        }
    await db.commit()
    assert (
        await submit_ag_ui_run(
            db,
            context=ctx,
            user=user,
            conversation=conv,
            request=request,
            run_input=body,
        )
        == bound
    )

    async def refusal() -> GateReason:
        with pytest.raises(GateRejected) as denied:
            await submit_ag_ui_run(
                db,
                context=ctx,
                user=user,
                conversation=conv,
                request=request,
                run_input=body.model_copy(update={"run_id": "fresh"}),
            )
        return denied.value.reason

    assert await refusal() == GateReason.UNSUPPORTED_FIELD
    await Worker(worker_id="old", maker=TestSession, types=(RUN_JOB,))._beat_worker()
    await db.refresh(conv)
    assert await refusal() == GateReason.WORKER_INCOMPATIBLE
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 1
    assert await db.scalar(select(func.count()).select_from(AgUiCommandReceipt)) == 1


@pytest.mark.parametrize("web", [False, True])
async def test_parent_pin_prevents_reconstruction_of_approval_after_company_rollback(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    web: bool,
) -> None:
    pending = await _pending(
        db, monkeypatch, _slot(FIRST, _approval("send", to="hidden")), recorded=False
    )
    pending.parent.metadata_json = {
        ADMISSION_METADATA_KEY: GatePolicy(
            pending.context.tenant_id, mode="enforce", surface="web_chat" if web else None
        ).to_snapshot()
    }
    await db.commit()
    with pytest.raises(GateRejected) as denied:
        await pending.verify(_resolved(FIRST, {"type": "reject", "message": "alice@example.test"}))
    assert denied.value.reason == (GateReason.STALE_POLICY if web else GateReason.UNSUPPORTED_FIELD)
    assert await db.scalar(select(func.count()).select_from(ApprovalRequest)) == 0


async def test_inbox_answer_keeps_the_protected_request_pending(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = await _pending(db, monkeypatch, _slot(FIRST, _approval("send", to="hidden")))
    context = waiting.context
    waiting.parent.metadata_json = {
        ADMISSION_METADATA_KEY: GatePolicy(context.tenant_id, mode="enforce").to_snapshot()
    }
    await db.commit()
    with pytest.raises(GateRejected) as denied:
        await resume_conversation(
            conversation=waiting.conversation,
            params=InputRespondParams(
                interrupt_id=FIRST,
                response={"decisions": [{"type": "reject", "message": "alice@example.test"}]},
            ),
            request_id="inbox-decision",
            request=None,
            db=db,
            user=CurrentUser(id=context.user_id, name="User", email="user@example.test"),
            context=context,
            approval_channel="inbox",
            approval_run_id=waiting.parent.id,
        )
    assert denied.value.reason == GateReason.UNSUPPORTED_FIELD
    assert await db.scalar(select(ApprovalRequest.status)) == "pending"
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 1


async def test_only_the_selected_fork_ancestry_inherits_its_producers_protection() -> None:
    saver = InMemorySaver()
    graph = conversation_graph(saver)
    cid, tenant_id, unprotected, protected = str(uuid4()), uuid4(), uuid4(), uuid4()
    config: RunnableConfig = {"configurable": run_configurable(cid, unprotected, tenant_id)}
    await graph.ainvoke({"messages": [HumanMessage(content="first")]}, config)
    original = await graph.aget_state(config)
    assert original.parent_config
    first_head = original.config["configurable"]["checkpoint_id"]
    fork: RunnableConfig = {
        "configurable": {
            **original.parent_config["configurable"],
            **run_configurable(cid, protected, tenant_id),
        }
    }
    await graph.ainvoke({"messages": [HumanMessage(content="sibling")]}, fork)
    other_head = (await graph.aget_state(config)).config["configurable"]["checkpoint_id"]
    assert other_head != first_head

    async def fork_at(head: str) -> str:
        selected, _ = await load_fork_checkpoint(
            saver,
            thread_id=cid,
            selected=head,
            target=head,
            expected=head,
            operation="edit",
            tenant_id=tenant_id,
            protected_producers=frozenset({str(protected)}),
        )
        return selected

    assert await fork_at(first_head) == first_head
    with pytest.raises(GateRejected) as denied:
        await fork_at(other_head)
    assert denied.value.reason == GateReason.UNSUPPORTED_FIELD


_V2_PIN: dict[str, Any] = {
    "action": "block",
    "configured_mode": "enforce",
    "detector_version": "ko-pii-1.15.2+common-kr-v2",
    "minimums": [
        {"action": "block", "direction": "ingress", "entities": ["SECRET"], "packs": ["common"]}
    ],
    "mode": "enforce",
    "prohibit_original": True,
    "published_version": None,
    "required_detector": "common",
    "surface": "web_chat",
    "template_ref": None,
    "tenant_etag": "",
    "tenant_id": "feedaabb-abcd-4abc-8fed-abcdefabcdef",
    "version": "98a8fdbd36e6df71dac2e353c482522c603a5cde73042e7829920b7a180b44e6",
}


async def test_a_pin_from_the_release_before_is_restored_and_accepted() -> None:
    tenant = UUID(_V2_PIN["tenant_id"])
    pinned = GatePolicy.from_snapshot(tenant, _V2_PIN)
    assert pinned.to_snapshot() == _V2_PIN
    assert protected_job_type(pinned.detector_version) == PREVIOUS_GATED_RUN_JOB
    assert await inspect_text(replace(pinned, action="redact"), "alice@example.test") == "[이메일]"
    with pytest.raises(GateRejected):
        await inspect_text(pinned, "alice@example.test")
    current = replace(pinned, detector_version=LOCAL_DETECTOR_VERSION)
    assert pinned.version != current.version and pinned.version in current.accepted_versions()
    assert current.version not in pinned.accepted_versions()
    for changed in (
        replace(current, action="redact"),
        replace(current, mode="observe"),
        replace(current, prohibit_original=False),
        replace(current, minimums=()),
        replace(current, tenant_id=uuid4()),
    ):
        assert pinned.version not in changed.accepted_versions()
    with pytest.raises(GateRejected) as edited:
        GatePolicy.from_snapshot(tenant, {**_V2_PIN, "action": "redact"})
    assert edited.value.reason == GateReason.STALE_POLICY


@pytest.mark.parametrize("change", [None, "policy", "unknown-detector"])
@pytest.mark.parametrize("detector", ["v1", "v2", "v3"])
async def test_an_approval_that_waited_over_a_detector_upgrade_is_resumed(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, detector: str, change: str | None
) -> None:
    waiting = await _pending(db, monkeypatch, _slot(FIRST, _approval("send", to="team")))
    tenant = await db.get_one(Tenant, waiting.context.tenant_id)

    async def publish(action: Literal["block", "redact"]) -> None:
        config = ConversationGateConfig(
            web_mode="enforce", on_detection=action, prohibit_original=True
        )
        tenant.settings = {
            **(tenant.settings or {}),
            SETTINGS_KEY: config.model_dump(mode="json"),
            WEB_PUBLISHED_KEY: True,
        }
        await db.commit()

    await publish("block")
    current = await current_web_ingress_policy(db, tenant.id)
    version = "v9" if change == "unknown-detector" else detector
    pinned = replace(current, detector_version=f"ko-pii-1.15.2+common-kr-{version}")
    waiting.parent.metadata_json = {ADMISSION_METADATA_KEY: pinned.to_snapshot()}
    await db.commit()
    if change == "policy":
        await publish("redact")
    answer = _resolved(FIRST, {"type": "approve"})
    if change is None:
        verified = await waiting.verify(answer)
        assert verified.parent_run.id == waiting.parent.id and verified.pending_interrupts
        return
    with pytest.raises(GateRejected) as denied:
        await waiting.verify(answer)
    assert denied.value.reason == GateReason.STALE_POLICY
